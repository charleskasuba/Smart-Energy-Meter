#include <WiFi.h>
#include <WiFiClientSecure.h>
#include <HTTPClient.h>
#include <PZEM004Tv30.h>
#include <Wire.h>
#include <LiquidCrystal_I2C.h>

// --- WiFi & Server Configurations ---
const char* WIFI_SSID = "Augustine";
const char* WIFI_PASS = "98765432";
// ⚡ Change this URL to your Render backend
// For local testing use: "http://192.168.x.x:5000/api/meter-data"
const char* SERVER_URL = "https://smart-energy-meter-3z9b.onrender.com/api/meter-data";

// --- Hardware Pin Definitions ---
const int RELAY1_PIN = 18; // Relay 1
const int RELAY2_PIN = 4;  // Relay 2

// --- Sensor & Display Instantiations ---
LiquidCrystal_I2C lcd(0x27, 20, 4); 
PZEM004Tv30 pzemPrimary(Serial2, 25, 26); // TX=25, RX=26

// --- Global Energy & Billing Variables ---
float p_voltage = 0, p_current = 0, p_power = 0, p_energy = 0, p_pf = 0;

// ZESCO Unit Allocation & Status
const float INITIAL_UNITS = 1.50; // Starting credit set to 1.5 Units
float remainingUnits = 1.50;
float usedUnits = 0.00;
float totalCostZMW = 0.00;
float previousEnergyKWh = -1.0;   // Differential tracking

// --- Reset Function ---
void resetMeter() {
  usedUnits = 0.00;
  remainingUnits = INITIAL_UNITS;
  totalCostZMW = 0.00;
  previousEnergyKWh = -1.0;
  pzemPrimary.resetEnergy();
  Serial.println("🔄 Meter RESET by server command");
  lcd.clear();
  lcd.setCursor(0, 0);
  lcd.print("Reset by Server!");
  delay(1500);
  lcd.clear();
}

// --- Timing Variables ---
unsigned long lastSend = 0;
unsigned long lastWiFiCheck = 0;

// --- Helper Function: Calculate ZESCO Tiered Cost (ZMW) ---
float calculateZescoCost(float totalKWh) {
  float cost = 0.0;
  if (totalKWh <= 0) return 0.0;

  if (totalKWh <= 100.0) {
    cost = totalKWh * 0.42;
  } else if (totalKWh <= 200.0) {
    cost = (100.0 * 0.42) + ((totalKWh - 100.0) * 1.19);
  } else if (totalKWh <= 400.0) {
    cost = (100.0 * 0.42) + (100.0 * 1.19) + ((totalKWh - 200.0) * 2.89);
  } else {
    cost = (100.0 * 0.42) + (100.0 * 1.19) + (200.0 * 2.89) + ((totalKWh - 400.0) * 4.12);
  }
  return cost;
}

void setup() {
  Serial.begin(115200);
  delay(1000);
  Serial.println("\n==============================================");
  Serial.println("SMART METER CORE INITIALIZED (ZESCO STANDARD)");
  Serial.println("==============================================");

  // Initialize Relays (Active LOW: LOW = ON, HIGH = OFF)
  pinMode(RELAY1_PIN, OUTPUT);
  pinMode(RELAY2_PIN, OUTPUT);
  digitalWrite(RELAY1_PIN, LOW); // Relay 1 ON
  digitalWrite(RELAY2_PIN, LOW); // Relay 2 ON

  // Initialize LCD
  Wire.begin(21, 22); 
  lcd.init();
  lcd.backlight();
  lcd.clear();
  lcd.setCursor(0, 0);
  lcd.print("Smart Meter Setup");
  lcd.setCursor(0, 1);
  lcd.print("Units Loaded: 1.50");

  lcd.clear();
  lcd.setCursor(0, 0);
  lcd.print("Connecting WiFi...");
  lcd.setCursor(0, 1);
  lcd.print(WIFI_SSID);

  WiFi.mode(WIFI_STA);
  WiFi.setAutoReconnect(true);
  WiFi.begin(WIFI_SSID, WIFI_PASS);
  
  int attempts = 0;
  while (WiFi.status() != WL_CONNECTED && attempts < 40) {
    delay(500);
    attempts++;
    lcd.setCursor(0, 2);
    lcd.print("Attempt ");
    lcd.print(attempts);
    lcd.print("/40      ");
  }

  lcd.clear();
  lcd.setCursor(0, 0);
  if (WiFi.status() == WL_CONNECTED) {
    lcd.print("WiFi Connected!");
    lcd.setCursor(0, 1);
    lcd.print(WiFi.localIP());
  } else {
    lcd.print("WiFi Failed!");
    lcd.setCursor(0, 1);
    lcd.print("Check credentials");
  }
  delay(2000);
  lcd.clear();
}

void loop() {
  unsigned long now = millis();

  // --- SAFE WIFI RECOVERY ---
  if (now - lastWiFiCheck >= 10000) {
    lastWiFiCheck = now;
    if (WiFi.status() != WL_CONNECTED) {
      Serial.println("⚠️ Wi-Fi disconnected. Attempting safe reconnect...");
      lcd.clear();
      lcd.setCursor(0, 0);
      lcd.print("WiFi Reconnecting");
      lcd.setCursor(0, 1);
      lcd.print("Please wait...");
      WiFi.disconnect();
      WiFi.begin(WIFI_SSID, WIFI_PASS);
    }
  }

  // --- DATA SAMPLING & API DELIVERY (Every 3 seconds) ---
  if (now - lastSend >= 3000) {
    lastSend = now;

    // Read Primary Mains from PZEM
    float raw_v = pzemPrimary.voltage();
    float raw_i = pzemPrimary.current();
    float raw_p = pzemPrimary.power();
    float raw_e = pzemPrimary.energy(); // PZEM raw energy in kWh
    float raw_pf = pzemPrimary.pf();
    
    // Assign values safely
    p_voltage = isnan(raw_v) ? 0.0 : raw_v;
    p_current = isnan(raw_i) ? 0.0 : raw_i;
    p_power   = isnan(raw_p) ? 0.0 : raw_p;
    p_energy  = isnan(raw_e) ? 0.0 : raw_e;
    p_pf      = isnan(raw_pf) ? 0.0 : raw_pf;

    // --- UNIT CONSUMPTION CALCULATION ---
    if (previousEnergyKWh < 0.0) {
      previousEnergyKWh = p_energy; // First initialization
    }

    float deltaKWh = p_energy - previousEnergyKWh;
    if (deltaKWh > 0.0) {
      usedUnits += deltaKWh;
      remainingUnits -= deltaKWh;
      if (remainingUnits < 0.0) remainingUnits = 0.0;
      previousEnergyKWh = p_energy;
    }

    // Calculate total cost spent according to ZESCO progressive rates
    totalCostZMW = calculateZescoCost(usedUnits);

    // --- RELAY PROTECTION: Emergency Shutdown Only ---
    // Relays are normally controlled by server dashboard (not overridden here)
    float percentUsed = (usedUnits / INITIAL_UNITS) * 100.0;
    String statusMsg = "NORMAL";

    if (remainingUnits <= 0.0) {
      // EMERGENCY: force all relays OFF (server trust requires time)
      digitalWrite(RELAY1_PIN, HIGH); 
      digitalWrite(RELAY2_PIN, HIGH);
      statusMsg = "OUT OF UNITS - SHUTDOWN";
    } else {
      // Do NOT force relays ON here - that would fight server commands
      // Server controls relay state via POST response
      if (percentUsed >= 80.0) {
        statusMsg = "CRITICAL (<20% Left)";
      } else if (percentUsed >= 60.0) {
        statusMsg = "WARNING (<40% Left)";
      }
    }

    // --- LCD DISPLAY UPDATE ---
    char rowBuffer[21];
    
    // Line 0: Voltage & Current
    snprintf(rowBuffer, sizeof(rowBuffer), "V:%5.1fV  I:%5.2fA", p_voltage, p_current);
    lcd.setCursor(0, 0); lcd.print(rowBuffer);

    // Line 1: Active Power & Power Factor
    snprintf(rowBuffer, sizeof(rowBuffer), "P:%5.0fW  PF: %4.2f", p_power, p_pf);
    lcd.setCursor(0, 1); lcd.print(rowBuffer);

    // Line 2: Remaining Units & Cost in ZMW
    snprintf(rowBuffer, sizeof(rowBuffer), "U:%4.2fkWh ZMW:%5.2f", remainingUnits, totalCostZMW);
    lcd.setCursor(0, 2); lcd.print(rowBuffer);

    // Line 3: System Status Banner
    lcd.setCursor(0, 3);
    if (remainingUnits <= 0.0) {
      lcd.print("Status: SHUTDOWN!!  ");
    } else if (percentUsed >= 80.0) {
      lcd.print("Status: CRITICAL!!  ");
    } else if (percentUsed >= 60.0) {
      lcd.print("Status: LOW UNITS!  ");
    } else {
      lcd.print("Status: OK          ");
    }

    // --- PRINT DIAGNOSTIC REPORT TO SERIAL ---
    Serial.println("\n--- SMART METER DIAGNOSTIC REPORT ---");
    Serial.printf("Primary Side (PZEM): V=%.1fV | I=%.3fA | P=%.1fW | PF=%.2f\n", 
                  p_voltage, p_current, p_power, p_pf);
    Serial.printf("Units Status: Initial=%.2f | Remaining=%.2f | Used=%.2f (%.1f%%)\n", 
                  INITIAL_UNITS, remainingUnits, usedUnits, percentUsed);
    Serial.printf("ZESCO Cost: ZMW %.2f | System Status: %s\n", 
                  totalCostZMW, statusMsg.c_str());
    Serial.println("-------------------------------------------------");

    // --- SEND API PAYLOAD ---
    if (WiFi.status() == WL_CONNECTED) {
      float p_power_kw = p_power / 1000.0;

      String json = "{\"primary_voltage\":" + String(p_voltage, 1)
        + ",\"primary_current\":" + String(p_current, 3)
        + ",\"primary_power_kw\":" + String(p_power_kw, 3)
        + ",\"primary_pf\":" + String(p_pf, 2)
        + ",\"remaining_units\":" + String(remainingUnits, 2)
        + ",\"used_units\":" + String(usedUnits, 2)
        + ",\"total_cost_zmw\":" + String(totalCostZMW, 2)
        + ",\"system_status\":\"" + statusMsg + "\""
        + "}";

      WiFiClientSecure client;
      client.setInsecure();
      HTTPClient http;
      http.begin(client, SERVER_URL);
      http.addHeader("Content-Type", "application/json");
      int httpResponseCode = http.POST(json);
      if (httpResponseCode > 0) {
        String response = http.getString();
        Serial.printf("📤 API Response [%d]: %s\n", httpResponseCode, response.c_str());

        // Parse relay commands from server response
        if (response.indexOf("\"relay1\":0") > 0) {
          digitalWrite(RELAY1_PIN, HIGH);
          Serial.println("  -> Relay 1 turned OFF by server");
        } else if (response.indexOf("\"relay1\":1") > 0) {
          digitalWrite(RELAY1_PIN, LOW);
          Serial.println("  -> Relay 1 turned ON by server");
        }
        if (response.indexOf("\"relay2\":0") > 0) {
          digitalWrite(RELAY2_PIN, HIGH);
          Serial.println("  -> Relay 2 turned OFF by server");
        } else if (response.indexOf("\"relay2\":1") > 0) {
          digitalWrite(RELAY2_PIN, LOW);
          Serial.println("  -> Relay 2 turned ON by server");
        }
        // Parse reset command from server
        if (response.indexOf("\"reset\":1") > 0) {
          resetMeter();
        }
      } else {
        Serial.printf("📤 API Error: %d\n", httpResponseCode);
      }
      http.end();
    } else {
      Serial.println("⚠️ API skipped: Wi-Fi offline");
    }
  }
}