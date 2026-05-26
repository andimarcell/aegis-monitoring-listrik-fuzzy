import json
import threading
import time
from datetime import datetime
from io import BytesIO

from flask import Flask, render_template, request, redirect, url_for, flash, jsonify, send_file
from flask_sqlalchemy import SQLAlchemy
from flask_login import LoginManager, UserMixin, login_user, login_required, logout_user, current_user
from werkzeug.security import generate_password_hash, check_password_hash

import pandas as pd
import paho.mqtt.client as mqtt
import requests
import telebot

BROKER = "broker.hivemq.com"
PORT = 1883
TOPIC_RELAY = "aegis_energy/kontrol_relay"

from logika_kontrol import tentukan_aksi 

# --- KONFIGURASI ---
TELEGRAM_TOKEN = '8266695014:AAHEhn-oXQNct-L3x2ulkVq8xwFhK5l9OtA'
CHAT_ID = '-1003885433933'
BATAS_DAYA_BAHAYA = 800
MAX_DAYA_RUMAH = 900
TARIF_PER_KWH = 1444.70

# --- VARIABEL MEMORI BARU (THRESHOLD) ---
level_peringatan_terkirim = 0 # 0=Aman, 1=0.03, 2=0.035, 3=0.04, 4=0.045, 5=0.05
user_sudah_merespon = False 
status_notif_terakhir = "AMAN"

DAFTAR_NAMA_RUANG = [
    "Kamar_Yu_Gita",   # Index 0
    "Kamar_Linggar",   # Index 1
    "Kamar_Yu_Anes",   # Index 2
    "Ruang_MesinCuci", # Index 3
    "Tempat_Jemuran"   # Index 4
]

def eksekusi_instan_ke_firebase(mode_baru):
    try:
        # 1. Ambil data dari Firebase
        url_total = "https://aegis2429-default-rtdb.firebaseio.com/total_rumah.json"
        res = requests.get(url_total)
        data_web = res.json()
        kuota = data_web.get('sisa_kuota', 0)
        waktu = datetime.now().hour
        
        # 2. Jalankan Logika Fuzzy
        angka_fuzzy, teks_status, aksi_relay, _ = tentukan_aksi(kuota, waktu, mode_baru)
        
        # 3. TEMBAK KE HARDWARE (MQTT) - INI YANG TADI KETINGGALAN
        paket_mqtt = {
            "nilai_fuzzy": round(angka_fuzzy, 2),
            "status_teks": teks_status,
            "perintah_relay": aksi_relay,
            "mode_sistem": mode_baru
        }
        try:
            client_mqtt = mqtt.Client(mqtt.CallbackAPIVersion.VERSION1)
            client_mqtt.connect(BROKER, PORT, 60)
            client_mqtt.publish(TOPIC_RELAY, json.dumps(paket_mqtt))
            client_mqtt.disconnect()
            print(f"🚀 [MQTT] Perintah {mode_baru} berhasil dikirim ke alat!")
            print(f"🚀 [MQTT] Perintah {mode_baru} berhasil dikirim ke alat!")
        except Exception as e_mqtt:
            print(f"⚠️ Gagal kirim MQTT: {e_mqtt}")

        # 4. UPDATE WEBSITE (FIREBASE)
        for i, nama in enumerate(DAFTAR_NAMA_RUANG):
            # i adalah nomor (0,1,2..), nama adalah teksnya
            url_ruangan = f"https://aegis2429-default-rtdb.firebaseio.com/ruangan/{i}.json"
            
            # Kita ambil data dari hasil Fuzzy (aksi_relay) pakai NAMA
            data_update = {
                "status_lampu": True if aksi_relay.get(f"{nama}_lampu") == "ON" else False,
                "status_stopkontak": True if aksi_relay.get(f"{nama}_colokan") == "ON" else False
            }
            
            # Kirim ke Firebase sesuai nomor indexnya
            requests.patch(url_ruangan, json=data_update)
            
        print(f"✅ Firebase Sinkron Berhasil!")
        
    except Exception as e:
        print(f"❌ Error Sinkronisasi: {e}")

def jalankan_bot():
    print("🤖 Bot Telegram standby (HTML Mode)...")
    bot_telinga.polling(none_stop=True, timeout=10, long_polling_timeout=5)

app = Flask(__name__)
app.config['SECRET_KEY'] = 'kuncirahasiaaegis2024'
app.config['SQLALCHEMY_DATABASE_URI'] = 'sqlite:///users.db'
app.config['SQLALCHEMY_TRACK_MODIFICATIONS'] = False

def update_sisa_kuota_dan_fuzzy():
    global data_realtime, MODE_SISTEM_GLOBAL, status_notif_terakhir
    global level_peringatan_terkirim, user_sudah_merespon
    
    try:
        url_total = "https://aegis2429-default-rtdb.firebaseio.com/total_rumah.json"
        response = requests.get(url_total)
        data_total = response.json()

        if data_total is not None:
            sisa_kuota = float(data_total.get('sisa_kuota', data_realtime.get('sisa_kuota', 0)))
            kwh = float(data_total.get('kwh_total', 0.0)) 
            daya_skrg = float(data_total.get('daya', 0.0))
            arus_skrg = float(data_total.get('arus', 0.0))
            tegangan_skrg = float(data_total.get('tegangan', 0.0))
            jam_skrg = datetime.now().hour
            msg_telegram = "" 
            st_fuzzy = "AMAN"
            angka_status = 0
            p_relay = {}
#            print("📦 ISI KERANJANG SAAT INI:", data_realtime)
            # ========================================================
            # 🔴 FASE KRITIS (>= 0.05 kWh)
            # ========================================================
            if kwh >= 0.05:
                st_fuzzy = "KRITIS"
                angka_status = 100
                
                if level_peringatan_terkirim < 6:
                    MODE_SISTEM_GLOBAL = "matiin_paksa"
                    p_relay = {f"ruang{i+1}_lampu": "OFF" for i in range(5)}
                    p_relay.update({f"ruang{i+1}_colokan": "OFF" for i in range(5)})
                    
                    eksekusi_instan_ke_firebase(MODE_SISTEM_GLOBAL) # Tombol Sakti!
                    
                    msg_telegram = f"🚨 <b>FASE KRITIS (MERAH)</b> 🚨\nBatas 0.05 kWh tercapai! Sistem mengambil alih dan <b>MEMUTUS LISTRIK</b> otomatis!"
                    level_peringatan_terkirim = 6
                    status_notif_terakhir = "KRITIS"
                else:
                    # Pertahankan status OFF jika sudah dimatikan sebelumnya
                    _, _, p_relay, _ = tentukan_aksi(sisa_kuota, jam_skrg, MODE_SISTEM_GLOBAL)

            # ========================================================
            # 🟡 FASE PERINGATAN (>= 0.03 kWh)
            # ========================================================
            elif kwh >= 0.03:
                st_fuzzy = "PERINGATAN"
                angka_status = 80
                
                # Izinkan Fuzzy / Keputusan User bekerja di fase Kuning
                _, _, p_relay, _ = tentukan_aksi(sisa_kuota, jam_skrg, MODE_SISTEM_GLOBAL)
                
                if kwh >= 0.048 and level_peringatan_terkirim < 5:
                    msg_telegram = f"🚨 <b>PEMUTUSAN LISTRIK (KRITIS)</b> 🚨\nPemakaian mencapai <b>{kwh} kWh</b>.\nBatas kuota habis. Sistem memutus aliran listrik sekarang!"
                    level_peringatan_terkirim = 5
                    status_notif_terakhir = "KRITIS_EXECUTED"

                # CEK LEVEL KUNING MANA YANG TERCAPAI
                if kwh >= 0.045 and level_peringatan_terkirim < 4:
                    msg_telegram = f"⚠️ <b>PERINGATAN (LAST)</b> ⚠️\nPemakaian: <b>{kwh} kWh</b>.\nListrik akan diputus paksa sebentar lagi di 0.05 kWh!"
                    level_peringatan_terkirim = 4
                    status_notif_terakhir = "PERINGATAN_LAST"
                    
                elif kwh >= 0.04 and level_peringatan_terkirim < 3:
                    msg_telegram = f"⚠️ <b>PERINGATAN (3)</b> ⚠️\nPemakaian naik ke <b>{kwh} kWh</b>.\nSistem menunggu keputusan user."
                    level_peringatan_terkirim = 3
                    status_notif_terakhir = "PERINGATAN_3"
                    
                elif kwh >= 0.035 and level_peringatan_terkirim < 2:
                    msg_telegram = f"⚠️ <b>PERINGATAN (2)</b> ⚠️\nPemakaian naik ke <b>{kwh} kWh</b>.\nSegera tentukan aksi!"
                    level_peringatan_terkirim = 2
                    status_notif_terakhir = "PERINGATAN_2"
                    
                elif kwh >= 0.03 and kwh < 0.035 and level_peringatan_terkirim < 1:
                    msg_telegram = f"⚠️ <b>PERINGATAN (1)</b> ⚠️\nPemakaian mencapai <b>{kwh} kWh</b>.\nSistem menunggu keputusan user."
                    level_peringatan_terkirim = 1
                    status_notif_terakhir = "PERINGATAN_1"

            # ========================================================
            # 🟢 FASE AMAN (< 0.03 kWh)
            # ========================================================
            else:
                level_peringatan_terkirim = 0 # Reset level kalau alat di-reset
                user_sudah_merespon = False
                status_notif_terakhir = "AMAN"
                
                # 🛠️ LOGIKA NYALA LAGI (AUTO-RECOVERY)
                if MODE_SISTEM_GLOBAL in ["mode_darurat", "matiin_paksa"]:
                    if 6 <= jam_skrg < 18:
                        MODE_SISTEM_GLOBAL = "optimasi_siang"
                    else:
                        MODE_SISTEM_GLOBAL = "optimasi_malam"
                        
                    eksekusi_instan_ke_firebase(MODE_SISTEM_GLOBAL)
                    print("🔄 AUTO-RECOVERY: Kuota aman, Fuzzy memulihkan sistem!")
                    bot_telinga.send_message(CHAT_ID, "✅ <b>SISTEM PULIH!</b>\nKuota kembali aman. Fuzzy telah memulihkan listrik ke mode normal.", parse_mode="HTML")

                angka_status, st_fuzzy_asli, p_relay, _ = tentukan_aksi(sisa_kuota, jam_skrg, MODE_SISTEM_GLOBAL)
                st_fuzzy = st_fuzzy_asli if st_fuzzy_asli != "" else "AMAN"

            # --- SINKRONISASI KE WEBSITE & FIREBASE ---
            data_realtime['status_fuzzy'] = st_fuzzy
            data_realtime['sisa_kuota'] = sisa_kuota
            data_realtime['daya'] = daya_skrg
            data_realtime['arus'] = arus_skrg
            data_realtime['tegangan'] = tegangan_skrg

            url_total_update = "https://aegis2429-default-rtdb.firebaseio.com/total_rumah.json"
            requests.patch(url_total_update, json={'status_fuzzy': st_fuzzy})

            # --- PENGIRIMAN DATA RELAY & NOTIFIKASI TELEGRAM ---
            try:
                DAFTAR_NAMA_RUANG = ["ruang1", "ruang2", "ruang3", "ruang4", "ruang5"] # Penyesuaian nama
                for i, nama in enumerate(DAFTAR_NAMA_RUANG):
                    url_ruangan = f"https://aegis2429-default-rtdb.firebaseio.com/ruangan/{i}.json"
                    data_update = {
                        "status_lampu": True if p_relay.get(f"{nama}_lampu") == "ON" else False,
                        "status_stopkontak": True if p_relay.get(f"{nama}_colokan") == "ON" else False
                    }
                    requests.patch(url_ruangan, json=data_update)

                if msg_telegram != "":
                    try:
                        bot_telinga.send_message(CHAT_ID, msg_telegram, parse_mode="HTML")
                    except Exception as e_tele:
                        print(f"⚠️ Gagal kirim Telegram: {e_tele}")

            except Exception as e_relay_error:
                print(f"❌ Gagal update status relay ke Firebase: {e_relay_error}")

    except Exception as e:
        print(f"❌ [AEGIS] Error di update_sisa_kuota_dan_fuzzy: {e}")


# ==========================================
# FUNGSI ROBOT PENJAGA (JANGAN DI DALAM IF)
# ==========================================
def robot_penjaga():
    while True:
        update_sisa_kuota_dan_fuzzy()
        time.sleep(5)

db = SQLAlchemy(app)
login_manager = LoginManager()
login_manager.init_app(app)
login_manager.login_view = 'login'

terakhir_kirim_notif = 0 
DAFTAR_RUANGAN = ["Kamar_Yu_Gita", "Kamar_Linggar", "Kamar_Yu_Anes", "Ruang_MesinCuci", "Tempat_Jemuran"]

# GANTI JADI BEGINI:
url_total = "https://aegis2429-default-rtdb.firebaseio.com/total_rumah.json"
data_realtime = requests.get(url_total).json() or {}

class User(UserMixin, db.Model):
    id = db.Column(db.Integer, primary_key=True)
    username = db.Column(db.String(100), unique=True)
    password = db.Column(db.String(200))
    role = db.Column(db.String(20))

@login_manager.user_loader
def load_user(user_id):
    return db.session.get(User, int(user_id))

def kirim_telegram(pesan):
    try:
        url = f"https://api.telegram.org/bot{TELEGRAM_TOKEN}/sendMessage"
        data = {"chat_id": CHAT_ID, "text": pesan, "parse_mode": "Markdown"}
        requests.post(url, data=data, timeout=5)
    except Exception as e:
        print(f"[TELEGRAM] Error: {e}")

@app.route('/', methods=['GET', 'POST'])
def login():
    if current_user.is_authenticated:
        return redirect(url_for('dashboard'))
    if request.method == 'POST':
        user = User.query.filter_by(username=request.form['username']).first()
        if user and check_password_hash(user.password, request.form['password']):
            login_user(user)
            return redirect(url_for('dashboard'))
        flash('Login Gagal!', 'danger')
    return render_template('login.html')

@app.route('/dashboard')
@login_required
def dashboard():
    return render_template('dashboard.html', user=current_user)

@app.route('/logout')
@login_required
def logout():
    logout_user()
    return redirect(url_for('login'))


@app.route('/get-data')
@login_required
def get_data():
    try:
        real_daya = data_realtime.get('daya', 0)
        real_tegangan = data_realtime.get('tegangan', 220)
        
        url_ruangan_fb = "https://aegis2429-default-rtdb.firebaseio.com/ruangan.json"
        res_ruangan = requests.get(url_ruangan_fb).json() or {} # Diubah jadi {}
        
        data_ruangan = []
        # Python sekarang langsung nyari nama aslinya di Firebase!
        for nama in DAFTAR_NAMA_RUANG:
            ruang = {}
            if isinstance(res_ruangan, dict):
                ruang = res_ruangan.get(nama, {}) # Ambil langsung misal: "Kamar_Linggar"
                
            data_ruangan.append({
                "nama": nama.replace("_", " "), 
                "daya": ruang.get('daya', 0), 
                "tegangan": real_tegangan, 
                "arus": ruang.get('arus', 0),
                "status": 1 if ruang.get('status_lampu') or ruang.get('status_stopkontak') else 0
            })

        return jsonify({
            "total_rumah": {
                "daya": round(real_daya, 1), 
                "tegangan": real_tegangan,
                "arus": data_realtime.get('arus', 0), 
                "beban": round((real_daya / MAX_DAYA_RUMAH) * 100) if MAX_DAYA_RUMAH > 0 else 0,
                "sisa_kuota": data_realtime.get('sisa_kuota', 0),
                "status_fuzzy": data_realtime.get('status_fuzzy', "AMAN")
            },
            "ruangan": data_ruangan
        })
    except Exception as e:
        print(f"❌ Error Dashboard: {e}")
        return jsonify({"error": str(e)}), 500

def init_db():
    with app.app_context():
        db.create_all()
        if not User.query.filter_by(username='admin').first():
            hashed_pw = generate_password_hash('admin123', method='pbkdf2:sha256')
            db.session.add(User(username='admin', password=hashed_pw, role='admin'))
            db.session.commit()

@app.route('/unduh_laporan')
@login_required
def unduh_laporan():
    # Tangkap parameter range dari HTML (contoh: ?range=1, ?range=10)
    rentang = request.args.get('range', 'all') 
    
    try:
        # 1. Tarik data riwayat dari Firebase
        url_riwayat = "https://aegis2429-default-rtdb.firebaseio.com/riwayat_pemakaian.json"
        res = requests.get(url_riwayat).json()
        
        if not res:
            flash("Belum ada data riwayat di Firebase!", "warning")
            return redirect(url_for('dashboard')) # Ganti 'dashboard' sesuai rute aslimu

        # 2. Ubah data Firebase jadi Tabel (DataFrame)
        if isinstance(res, dict):
            df = pd.DataFrame.from_dict(res, orient='index') 
        else:
            df = pd.DataFrame(res) 

        # (Catatan: Semua opsi download saat ini akan menarik seluruh data mentah dulu 
        # sampai format tanggal dari ESP32 dirapikan oleh Linggar)

        # 3. Sulap jadi file CSV
        output = BytesIO()
        df.to_csv(output, index=False)
        output.seek(0)
        
        # 4. Lempar ke laptop user dengan nama yang dinamis
        nama_file = f"Riwayat_AEGIS_Range_{rentang}_{datetime.now().strftime('%Y-%m-%d')}.csv"
        return send_file(output, mimetype="text/csv", as_attachment=True, download_name=nama_file)

    except Exception as e:
        print(f"❌ Error Download: {e}")
        return f"Terjadi kesalahan saat download: {e}", 500

@app.route('/ubah_saklar', methods=['POST'])
@login_required
def ubah_saklar():
    data = request.get_json()
    ruangan_id = data['ruangan_id']  
    jenis = data.get('jenis_perangkat', 'status_lampu') 
    
    # INI SATPAMNYA: Memaksa wujud data menjadi Boolean (True/False) murni
    status_baru = bool(data['status'])     

    FIREBASE_URL = "https://aegis2429-default-rtdb.firebaseio.com"
    url_target = f"{FIREBASE_URL}/ruangan/{ruangan_id}.json"
    
    try:
        # Kirim data ke Firebase sesuai jalurnya
        if jenis == 'status_stopkontak':
            requests.patch(url_target, json={"status_stopkontak": status_baru})
        else:
            requests.patch(url_target, json={"status_lampu": status_baru})
            
        print(f"[FIREBASE] Sukses ubah {jenis} Ruangan {ruangan_id} jadi {status_baru}")
        return jsonify({"pesan": "Perintah sukses dikirim ke Firebase!", "status": status_baru})
    except Exception as e:
        print(f"[ERROR FIREBASE] {e}")
        return jsonify({"pesan": "Gagal ke Firebase"}), 500

import requests # Pastikan baris ini ada di paling atas app.py kalau belum ada

@app.route('/tambah_ruang', methods=['POST'])
def tambah_ruang():
    data = request.json
    nama_ruang = data.get('nama')

    # Template settingan default ruangan baru biar UI-nya gak error
    ruangan_baru = {
        "nama": nama_ruang,
        "arus_lampu": 0,
        "arus_stopkontak": 0,
        "daya": 0,
        "kwh_ruangan": 0,
        "status_lampu": False,
        "status_stopkontak": False
    }

    firebase_url = "https://aegis2429-default-rtdb.firebaseio.com/ruangan.json"
    
    # Tarik dulu data yang lama
    resp = requests.get(firebase_url)
    ruangan_list = resp.json()
    if ruangan_list is None:
        ruangan_list = []

    # Tambahkan ruangan baru dan lempar balik ke Firebase
    ruangan_list.append(ruangan_baru)
    requests.put(firebase_url, json=ruangan_list)

    return jsonify({"pesan": f"Ruangan '{nama_ruang}' berhasil ditambahkan!"})

@app.route('/hapus_ruang', methods=['POST'])
def hapus_ruang():
    data = request.json
    ruangan_id = data.get('ruangan_id')

    firebase_url = "https://aegis2429-default-rtdb.firebaseio.com/ruangan.json"
    resp = requests.get(firebase_url)
    ruangan_list = resp.json()

    # Cek dan hapus sesuai index
    if ruangan_list and 0 <= ruangan_id < len(ruangan_list):
        del ruangan_list[ruangan_id]
        requests.put(firebase_url, json=ruangan_list)
        return jsonify({"pesan": "Ruangan berhasil dihapus!"})

    return jsonify({"pesan": "Gagal menghapus ruangan"}), 400

from flask import Response

from datetime import datetime, timedelta # Pastikan ada import timedelta

@app.route('/api/terima_data', methods=['POST'])
def terima_data_esp32():
    global data_realtime
    try:
        data = request.get_json()
        if data:
            v = float(data.get('v', 220))
            i = float(data.get('i', 0))
            p = v * i
            kuota_skrg = float(data.get('sisa_kuota', 0))

            # 1. Update Dashboard Atas
            url_total = "https://aegis2429-default-rtdb.firebaseio.com/total_rumah.json"
            requests.patch(url_total, json={"tegangan": v, "arus": i, "daya": p, "sisa_kuota": kuota_skrg})

            # 2. Update Grafik (PENTING: Biar grafik jalan!)
            url_riwayat = "https://aegis2429-default-rtdb.firebaseio.com/riwayat_pemakaian.json"
            requests.post(url_riwayat, json={"waktu": datetime.now().strftime("%H:%M:%S"), "daya": p})

            return jsonify({"status": "success"}), 200
    except Exception as e:
        print(f"❌ Error: {e}")
        return jsonify({"status": "error"}), 500

MODE_SISTEM_GLOBAL = "optimasi_malam"
bot_telinga = telebot.TeleBot(TELEGRAM_TOKEN)

@bot_telinga.message_handler(commands=['status'])
def handle_status(message):
    global MODE_SISTEM_GLOBAL 
    nama_mode = MODE_SISTEM_GLOBAL.replace('_', ' ').title() 
    teks = (f"🛡️ <b>AEGIS STATUS ONLINE</b>\n"
            f"━━━━━━━━━━━━━━━\n"
            f"✅ Firebase Sinkron!\n"
            f"⚙️ Mode: {nama_mode}\n"
            f"📊 Data telah diperbarui otomatis.")          
    bot_telinga.reply_to(message, teks, parse_mode="HTML")

@bot_telinga.message_handler(commands=['cek_token'])
def handle_token(message):
    global data_realtime
    # Ambil data sisa kuota dari memori, default 0 kalau kosong
    sisa = data_realtime.get('sisa_kuota', 0) 
    bot_telinga.reply_to(message, f"🔋 <b>SISA TOKEN:</b> {round(sisa, 2)}%", parse_mode="HTML")

@bot_telinga.message_handler(commands=['nyalakan_semua'])
def handle_on(message):
    global MODE_SISTEM_GLOBAL, user_sudah_merespon
    user_sudah_merespon = True # <--- Catat bahwa user sudah merespon peringatan!
    MODE_SISTEM_GLOBAL = "semua_nyala"
    eksekusi_instan_ke_firebase(MODE_SISTEM_GLOBAL)
    bot_telinga.reply_to(message, "💡 <b>SISTEM NYALA:</b> Semua saklar ON dan Dashboard diupdate.", parse_mode="HTML")

@bot_telinga.message_handler(commands=['padamkan_semua'])
def handle_off(message):
    global MODE_SISTEM_GLOBAL, user_sudah_merespon
    user_sudah_merespon = True # <--- Catat bahwa user sudah merespon peringatan!
    MODE_SISTEM_GLOBAL = "matiin_paksa"
    eksekusi_instan_ke_firebase(MODE_SISTEM_GLOBAL)
    bot_telinga.reply_to(message, "🌑 <b>SISTEM PADAM:</b> Semua saklar OFF dan Dashboard diupdate.", parse_mode="HTML")

@bot_telinga.message_handler(commands=['mode_siang'])
def handle_siang(message):
    global MODE_SISTEM_GLOBAL, user_sudah_merespon
    user_sudah_merespon = True # <--- Catat bahwa user sudah merespon peringatan!
    MODE_SISTEM_GLOBAL = "optimasi_siang"
    eksekusi_instan_ke_firebase(MODE_SISTEM_GLOBAL)
    bot_telinga.reply_to(message, "☀️ <b>MODE SIANG Aktif!</b>", parse_mode="HTML")

@bot_telinga.message_handler(commands=['help'])
def handle_help(message):
    # Command ini tidak butuh user_sudah_merespon karena sifatnya hanya mengecek info
    teks = ("/status - Cek status\n/cek_token - Cek sisa kuota\n/nyalakan_semua - ON\n/padamkan_semua - OFF\n/mode_siang - Siang\n/mode_malam - Malam")
    bot_telinga.reply_to(message, teks)

def jalankan_bot():
    print("🤖 Bot Telegram AEGIS standby...")
    bot_telinga.polling(none_stop=True, timeout=5)

if __name__ == '__main__':
    init_db()
    
    # Jalankan Bot & Penjaga (Thread dipercepat sedikit)
    threading.Thread(target=jalankan_bot, daemon=True).start()
    threading.Thread(target=robot_penjaga, daemon=True).start()

    print("🚀 AEGIS SYSTEM ONLINE!")
    app.run(host='0.0.0.0', port=5000, debug=True, use_reloader=False)