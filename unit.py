"""
SMART ENERGY METER - ESP32 DATA INGESTION
Receives power data from ESP32 and predicts health via KNN.
"""

from datetime import datetime

from flask import Flask, jsonify, send_from_directory, request
from flask_cors import CORS
from flask_socketio import SocketIO
from collections import deque
import joblib
import warnings
import sys

warnings.filterwarnings('ignore')

app = Flask(__name__)
CORS(app)
socketio = SocketIO(app, cors_allowed_origins="*")

# Load KNN Model
print("="*60)
print("LOADING KNN SMART METER MODEL")
print("="*60)

try:
    model_data = joblib.load('knn_transformer_model.joblib')
    knn_model = model_data['model']
    scaler = model_data['scaler']
    label_encoder = model_data['label_encoder']
    print(f"✅ KNN Model loaded!")
    print(f"   Accuracy: {model_data['accuracy']*100:.2f}%")
    print(f"   Classes: {list(label_encoder.classes_)}")
except Exception as e:
    print(f"❌ Model not found: {e}")
    print("   Please ensure 'knn_transformer_model.joblib' exists in the current directory")
    sys.exit(1)

class MeterMonitor:
    def __init__(self):
        self.current_data = {
            'reading_id': 0,
            'voltage': 0,
            'current': 0,
            'power': 0,
            'energy_kwh': 0,
            'total_energy_kwh': 0,
            'cost': 0,
            'units_remaining': 1.5,
            'units_percentage': 100.0,
            'units_status': 'GOOD',
            'health_status': 'Healthy',
            'health_confidence': 85.0,
            'health_probabilities': {},
            'timestamp': ''
        }
        self.data_history = deque(maxlen=50)
        self.alerts = deque(maxlen=30)
        self.recommendations = deque(maxlen=10)
        self.running = True
        self.reading_count = 0
        self.tariff = 3.5  # ZMW per kWh
        self.block_energy = 0
        self.total_energy = 0
        self.units_remaining_val = 1.5
        self.last_energy = 0  # Track energy for reset detection
        self.relay1_on = True
        self.relay2_on = True
        self.reset_pending = False
        
    def predict_health(self, voltage, current, power, block_energy):
        """
        Predict health status using KNN model
        block_energy should be between 0-5 kWh (NOT total energy)
        """
        try:
            # Use block energy (0-5 kWh) for prediction
            cost = block_energy * self.tariff
            
            # Scale down for model (was trained on 0-0.5 kWh range)
            energy_for_model = block_energy / 10  # Scale 0-5 to 0-0.5
            cost_for_model = energy_for_model * self.tariff
            
            features = [[voltage, current, power, energy_for_model, cost_for_model]]
            features_scaled = scaler.transform(features)
            prediction = knn_model.predict(features_scaled)[0]
            health_status = label_encoder.inverse_transform([prediction])[0]
            probabilities = knn_model.predict_proba(features_scaled)[0]
            confidence = max(probabilities) * 100
            probs_dict = {status: probabilities[i] for i, status in enumerate(label_encoder.classes_)}
            return health_status, confidence, probs_dict
        except Exception as e:
            print(f"Prediction error: {e}")
            return 'Healthy', 85.0, {}
    
    def parse_proteus_data(self, line):
        """Parse data from Proteus with enhanced error handling"""
        try:
            line = line.strip()
            if not line:
                return False
            
            # Skip header lines
            if line.startswith('Voltage') or 'Voltage' in line or line.startswith('V,'):
                print("📋 Skipping header line")
                return False
            
            # Debug: Print raw line
            print(f"📥 Raw: {line}")
            
            # Try different delimiters
            parts = None
            for delimiter in [',', '\t', ';', '|', ' ']:
                if delimiter in line:
                    parts = line.split(delimiter)
                    if len(parts) >= 8:
                        print(f"   Split by '{delimiter}': {len(parts)} parts")
                        break
            
            if not parts or len(parts) < 8:
                print(f"❌ Not enough values: got {len(parts) if parts else 0}, need 8")
                return False
            
            # Extract and clean values
            try:
                # Try direct conversion first
                voltage = float(parts[0].strip())
                current = float(parts[1].strip())
                power = float(parts[2].strip())
                energy_from_proteus = float(parts[3].strip())
                cost_from_proteus = float(parts[4].strip())
                units_from_proteus = float(parts[5].strip())
                percentage = float(parts[6].strip())
                status = parts[7].strip()
            except ValueError as ve:
                print(f"⚠️ Value error: {ve}")
                # Try cleaning each part
                cleaned = []
                for p in parts[:7]:  # First 7 should be numbers
                    try:
                        # Remove any non-numeric characters except decimal point
                        cleaned_str = ''.join(c for c in p.strip() if c.isdigit() or c == '.' or c == '-')
                        cleaned.append(float(cleaned_str))
                    except:
                        cleaned.append(0.0)
                
                if len(cleaned) >= 7:
                    voltage, current, power, energy_from_proteus, cost_from_proteus, units_from_proteus, percentage = cleaned[:7]
                    status = parts[7].strip() if len(parts) > 7 else "UNKNOWN"
                else:
                    return False
            
            # Validate values
            if voltage <= 0 or voltage > 300:
                print(f"⚠️ Invalid voltage: {voltage}")
                return False
            
            self.reading_count += 1
            
            # Check for unit reset (when energy decreases significantly)
            if self.block_energy > energy_from_proteus and abs(self.block_energy - energy_from_proteus) > 1:
                print(f"\n🔄 UNITS RESET DETECTED!")
                print(f"   Previous energy: {self.block_energy:.3f} kWh")
                print(f"   New energy: {energy_from_proteus:.3f} kWh")
                print(f"   Total used in block: {self.block_energy:.3f} kWh\n")
                
                # Add to total energy
                self.total_energy += self.block_energy
            
            # Update values
            self.block_energy = energy_from_proteus
            self.units_remaining_val = units_from_proteus
            
            # Get KNN prediction
            health_status, confidence, probs = self.predict_health(
                voltage, current, power, self.block_energy
            )
            
            self.current_data = {
                'reading_id': self.reading_count,
                'voltage': round(voltage, 1),
                'current': round(current, 2),
                'power': round(power, 1),
                'energy_kwh': round(self.block_energy, 5),
                'total_energy_kwh': round(self.total_energy + self.block_energy, 5),
                'cost': round(cost_from_proteus, 2),
                'units_remaining': round(self.units_remaining_val, 2),
                'units_percentage': round(percentage, 1),
                'units_status': status,
                'health_status': health_status,
                'health_confidence': round(confidence, 1),
                'health_probabilities': probs,
                'relay1_on': self.relay1_on,
                'relay2_on': self.relay2_on,
                'timestamp': datetime.now().strftime('%H:%M:%S')
            }
            
            # Generate alerts and recommendations
            self.generate_alerts()
            self.generate_recommendations()
            
            # Store history
            self.data_history.append(self.current_data.copy())
            
            # Emit via WebSocket
            socketio.emit('data_update', self.current_data)
            
            # Print to console
            self.print_reading()
            return True
                
        except Exception as e:
            print(f"❌ Parse error: {e}")
            import traceback
            traceback.print_exc()
            return False
    
    def print_reading(self):
        data = self.current_data
        # Health status icon
        if data['health_status'] == 'Healthy':
            status_icon = "🟢"
        elif data['health_status'] == 'Monitor':
            status_icon = "🟡"
        elif data['health_status'] == 'Warning':
            status_icon = "🟠"
        else:
            status_icon = "🔴"
        
        # Units status icon
        if data['units_percentage'] > 70:
            unit_icon = "✅"
        elif data['units_percentage'] > 50:
            unit_icon = "⚠️"
        elif data['units_percentage'] > 30:
            unit_icon = "🔴"
        else:
            unit_icon = "💀"
        
        print(f"{status_icon} #{data['reading_id']:4d} | "
              f"V={data['voltage']:.1f}V | "
              f"I={data['current']:.2f}A | "
              f"P={data['power']:.1f}W | "
              f"E={data['energy_kwh']:.3f}kWh | "
              f"Cost={data['cost']:.2f}ZMW | "
              f"Units={data['units_remaining']:.2f}/1.5 ({data['units_percentage']:.0f}%) {unit_icon} | "
              f"KNN={data['health_status']} ({data['health_confidence']:.0f}%)")
    
    def generate_alerts(self):
        alerts = []
        data = self.current_data
        
        if data['units_percentage'] <= 10:
            alerts.append({'timestamp': data['timestamp'], 'type': 'emergency', 
                          'message': f"💀 EMERGENCY! Only {data['units_remaining']:.2f} units left!"})
        elif data['units_percentage'] <= 30:
            alerts.append({'timestamp': data['timestamp'], 'type': 'critical',
                          'message': f"🔴 CRITICAL! {data['units_remaining']:.2f} units left ({data['units_percentage']:.0f}%)"})
        elif data['units_percentage'] <= 50:
            alerts.append({'timestamp': data['timestamp'], 'type': 'warning',
                          'message': f"⚠️ WARNING! {data['units_remaining']:.2f} units remaining"})
        
        # Health alerts
        if data['health_status'] == 'Critical':
            alerts.append({'timestamp': data['timestamp'], 'type': 'critical',
                          'message': f"🚨 CRITICAL health condition detected! Confidence: {data['health_confidence']:.0f}%"})
        elif data['health_status'] == 'Failure':
            alerts.append({'timestamp': data['timestamp'], 'type': 'emergency',
                          'message': f"💀 FAILURE predicted! Immediate inspection needed!"})
        elif data['health_status'] == 'Warning':
            alerts.append({'timestamp': data['timestamp'], 'type': 'warning',
                          'message': f"⚠️ Warning health condition detected"})
        
        for alert in alerts:
            if len(self.alerts) >= 30:
                self.alerts.pop()
            self.alerts.appendleft(alert)
            socketio.emit('new_alert', alert)
    
    def generate_recommendations(self):
        recs = []
        data = self.current_data
        
        if data['units_percentage'] <= 10:
            recs.append({'type': 'emergency', 'priority': 'CRITICAL',
                        'message': 'IMMEDIATE RECHARGE REQUIRED!',
                        'actions': ['Purchase new units NOW', 'Reduce usage immediately', 'Prepare for disconnection']})
        elif data['units_percentage'] <= 30:
            recs.append({'type': 'critical', 'priority': 'HIGH',
                        'message': f'Low units: {data["units_remaining"]:.2f}/1.5',
                        'actions': ['Recharge within 24 hours', 'Monitor usage closely', 'Reduce consumption']})
        elif data['units_percentage'] <= 50:
            recs.append({'type': 'warning', 'priority': 'MEDIUM',
                        'message': f'Units at {data["units_percentage"]:.0f}%',
                        'actions': ['Plan recharge soon', 'Check usage pattern', 'Consider energy saving']})
        else:
            recs.append({'type': 'normal', 'priority': 'LOW',
                        'message': f'Units good: {data["units_remaining"]:.2f}/1.5',
                        'actions': ['Continue efficient usage', 'Regular monitoring', 'Track consumption']})
        
        # Health recommendations
        if data['health_status'] == 'Failure':
            recs.append({'type': 'critical', 'priority': 'HIGH',
                        'message': 'KNN Model predicts potential system failure',
                        'actions': ['Check power quality immediately', 'Inspect all connections', 'Verify meter calibration', 'Call technician']})
        elif data['health_status'] == 'Critical':
            recs.append({'type': 'critical', 'priority': 'HIGH',
                        'message': 'Critical health condition detected',
                        'actions': ['Reduce load immediately', 'Check for overheating', 'Monitor voltage stability']})
        elif data['health_status'] == 'Warning':
            recs.append({'type': 'warning', 'priority': 'MEDIUM',
                        'message': 'Warning: Unusual pattern detected',
                        'actions': ['Review consumption pattern', 'Check for issues', 'Monitor closely']})
        
        self.recommendations.clear()
        for rec in recs:
            self.recommendations.append(rec)
        
        socketio.emit('recommendations_update', {'recommendations': list(self.recommendations)})

    def ingest_esp32_data(self, data):
        voltage = float(data.get('primary_voltage', 0))
        current = float(data.get('primary_current', 0))
        power = float(data.get('primary_power_kw', 0)) * 1000
        remaining = float(data.get('remaining_units', 0))
        used = float(data.get('used_units', 0))
        cost = float(data.get('total_cost_zmw', 0))
        status = data.get('system_status', 'NORMAL')
        pf = float(data.get('primary_pf', 0))

        percentage = (remaining / 1.5) * 100
        if percentage < 0:
            percentage = 0
        if percentage > 100:
            percentage = 100

        self.reading_count += 1
        self.block_energy = used
        self.units_remaining_val = remaining

        health_status, confidence, probs = self.predict_health(voltage, current, power, used)

        self.current_data = {
            'reading_id': self.reading_count,
            'voltage': round(voltage, 1),
            'current': round(current, 2),
            'power': round(power, 1),
            'energy_kwh': round(used, 5),
            'total_energy_kwh': round(used, 5),
            'cost': round(cost, 2),
            'units_remaining': round(remaining, 2),
            'units_percentage': round(percentage, 1),
            'units_status': status,
            'health_status': health_status,
            'health_confidence': round(confidence, 1),
            'health_probabilities': probs,
            'relay1_on': self.relay1_on,
            'relay2_on': self.relay2_on,
            'timestamp': datetime.now().strftime('%H:%M:%S')
        }

        self.generate_alerts()
        self.generate_recommendations()
        self.data_history.append(self.current_data.copy())
        socketio.emit('data_update', self.current_data)
        self.print_reading()
        return True

monitor = MeterMonitor()

@app.route('/')
def index():
    return send_from_directory('.', 'meter_dashboard.html')

@app.route('/api/current-data')
def get_current_data():
    return jsonify({'success': True, 'data': monitor.current_data})

@app.route('/api/history')
def get_history():
    return jsonify({'success': True, 'data': list(monitor.data_history)})

@app.route('/api/alerts')
def get_alerts():
    return jsonify({'success': True, 'alerts': list(monitor.alerts)})

@app.route('/api/recommendations')
def get_recommendations():
    return jsonify({'success': True, 'recommendations': list(monitor.recommendations)})

@app.route('/api/stats')
def get_stats():
    stats = {
        'total_readings': monitor.reading_count,
        'total_energy_used': round(monitor.total_energy + monitor.block_energy, 3),
        'alert_count': len(monitor.alerts),
        'current_units': monitor.units_remaining_val,
        'tariff': monitor.tariff
    }
    return jsonify({'success': True, 'stats': stats})

@app.route('/api/relay/<int:relay>/<action>')
def control_relay(relay, action):
    if relay not in (1, 2):
        return jsonify({'success': False, 'message': 'Relay must be 1 or 2'})
    if action == 'on':
        if relay == 1:
            monitor.relay1_on = True
        else:
            monitor.relay2_on = True
    elif action == 'off':
        if relay == 1:
            monitor.relay1_on = False
        else:
            monitor.relay2_on = False
    elif action == 'toggle':
        if relay == 1:
            monitor.relay1_on = not monitor.relay1_on
        else:
            monitor.relay2_on = not monitor.relay2_on
    else:
        return jsonify({'success': False, 'message': 'Action must be on/off/toggle'})
    state = monitor.relay1_on if relay == 1 else monitor.relay2_on
    socketio.emit('relay_update', {'relay': relay, 'on': state})
    print(f"{'🔌' if state else '⛔'} Relay {relay} turned {'ON' if state else 'OFF'}")
    return jsonify({'success': True, 'relay': relay, 'on': state})

@app.route('/api/meter-data', methods=['POST'])
def receive_meter_data():
    data = request.get_json(silent=True) or {}
    monitor.ingest_esp32_data(data)
    reset_cmd = 1 if monitor.reset_pending else 0
    if monitor.reset_pending:
        monitor.reset_pending = False
        print("  -> Reset command sent to ESP32")
    return jsonify({
        'success': True,
        'relay1': 1 if monitor.relay1_on else 0,
        'relay2': 1 if monitor.relay2_on else 0,
        'reset': reset_cmd
    })

@app.route('/api/relay/status')
def relay_status():
    return jsonify({'success': True, 'relay1_on': monitor.relay1_on, 'relay2_on': monitor.relay2_on})

@app.route('/api/reset', methods=['POST'])
def reset_monitor():
    monitor.reset_pending = True
    monitor.__init__()
    monitor.reset_pending = True
    print("\n🔄 Monitor data reset - ESP32 will reset on next POST")
    socketio.emit('data_update', monitor.current_data)
    return jsonify({'success': True, 'message': 'Monitor reset successfully'})



if __name__ == '__main__':
    print("="*60)
    print("SMART ENERGY METER - ESP32 ONLY MODE")
    print("KNN AI-Powered Health Monitoring System")
    print("="*60)
    print("\n⏳ Waiting for ESP32 data...")
    print("📊 Dashboard: http://localhost:5000")
    print("\n" + "="*60)
    
    try:
        socketio.run(app, host='0.0.0.0', port=5000, debug=False, allow_unsafe_werkzeug=True)
    except KeyboardInterrupt:
        print("\n\n👋 Shutting down...")
        monitor.running = False
        sys.exit(0)