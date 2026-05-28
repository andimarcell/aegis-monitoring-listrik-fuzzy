import json
import threading
import time
from datetime import datetime
from io import BytesIO

from flask import (
    Flask,
    render_template,
    request,
    redirect,
    url_for,
    flash,
    jsonify,
    send_file,
)
from flask_sqlalchemy import SQLAlchemy
from flask_login import (
    LoginManager,
    UserMixin,
    login_user,
    login_required,
    logout_user,
    current_user,
)
from werkzeug.security import generate_password_hash, check_password_hash

import pandas as pd
import paho.mqtt.client as mqtt
import requests
import telebot

# Mengimpor modul kontrol logika fuzzy
from logika_kontrol import tentukan_aksi

# --- KONFIGURASI AEGIS ---
BROKER = "broker.hivemq.com"
PORT = 1883
TOPIC_RELAY = "aegis_energy/kontrol_relay"

TELEGRAM_TOKEN = "8266695014:AAHEhn-oXQNct-L3x2ulkVq8xwFhK5l9OtA"
CHAT_ID = "-1003885433933"
BATAS_DAYA_BAHAYA = 800
MAX_DAYA_RUMAH = 900
TARIF_PER_KWH = 1444.70

# --- VARIABEL MEMORI (THRESHOLD) ---
level_peringatan_terkirim = 0  # 0=Aman, 1=0.03, 2=0.035, 3=0.04, 4=0.045, 5=0.05
user_sudah_merespon = False
status_notif_terakhir = "AMAN"

DAFTAR_NAMA_RUANG = [
    "Kamar_Yu_Gita",  # Index 0
    "Kamar_Linggar",  # Index 1
    "Kamar_Yu_Anes",  # Index 2
    "Ruang_MesinCuci",  # Index 3
    "Tempat_Jemuran",  # Index 4
]

app = Flask(__name__)
app.config["SECRET_KEY"] = "kuncirahasiaaegis2024"
app.config["SQLALCHEMY_DATABASE_URI"] = "sqlite:///users.db"
app.config["SQLALCHEMY_TRACK_MODIFICATIONS"] = False

db = SQLAlchemy(app)
login_manager = LoginManager()
login_manager.init_app(app)
login_manager.login_view = "login"

# Inisialisasi awal variabel data_realtime
data_realtime = {}


class User(UserMixin, db.Model):
    id = db.Column(db.Integer, primary_key=True)
    username = db.Column(db.String(100), unique=True)
    password = db.Column(db.String(200))
    role = db.Column(db.String(20))


@login_manager.user_loader
def load_user(user_id):
    return db.session.get(User, int(user_id))


def eksekusi_instan_ke_firebase(mode_baru):
    try:
        url_total = "https://aegis2429-default-rtdb.firebaseio.com/total_rumah.json"
        res = requests.get(url_total)
        data_web = res.json()
        kuota = data_web.get("sisa_kuota", 0) if data_web else 0
        waktu = datetime.now().hour

        # Jalankan Logika Fuzzy
        angka_fuzzy, teks_status, aksi_relay, _ = tentukan_aksi(kuota, waktu, mode_baru)

        # Mengirim data ke hardware via MQTT
        paket_mqtt = {
            "nilai_fuzzy": round(angka_fuzzy, 2),
            "status_teks": teks_status,
            "perintah_relay": aksi_relay,
            "mode_sistem": mode_baru,
        }
        try:
            client_mqtt = mqtt.Client(mqtt.CallbackAPIVersion.VERSION1)
            client_mqtt.connect(BROKER, PORT, 60)
            client_mqtt.publish(TOPIC_RELAY, json.dumps(paket_mqtt))
            client_mqtt.disconnect()
            print(f"🚀 [MQTT] Perintah {mode_baru} berhasil dikirim ke alat!")
        except Exception as e_mqtt:
            print(f"⚠️ Gagal kirim MQTT: {e_mqtt}")

        # Update data ruangan secara kolektif di Firebase (Harmonisasi Jalur Teks)
        for i, nama in enumerate(DAFTAR_NAMA_RUANG):
            url_ruangan = (
                f"https://aegis2429-default-rtdb.firebaseio.com/ruangan/{nama}.json"
            )

            data_update = {
                "status_lampu": (
                    True if aksi_relay.get(f"{nama}_lampu") == "ON" else False
                ),
                "status_stopkontak": (
                    True if aksi_relay.get(f"{nama}_colokan") == "ON" else False
                ),
            }
            requests.patch(url_ruangan, json=data_update)

        print(f"✅ Firebase Sinkron Berhasil!")

    except Exception as e:
        print(f"❌ Error Sinkronisasi: {e}")


def update_sisa_kuota_dan_fuzzy():
    global data_realtime, MODE_SISTEM_GLOBAL, status_notif_terakhir
    global level_peringatan_terkirim, user_sudah_merespon

    try:
        url_total = "https://aegis2429-default-rtdb.firebaseio.com/total_rumah.json"
        url_pengaturan = "https://aegis2429-default-rtdb.firebaseio.com/pengaturan.json"
        
        res_total = requests.get(url_total).json() or {}
        res_pengaturan = requests.get(url_pengaturan).json() or {}

        # Membaca token baru yang diinput di Web & sisa kWh aktif saat ini
        token_dibeli = float(res_pengaturan.get("token_dibeli", 0.0))
        sisa_kwh_aktif = float(res_total.get("sisa_kwh_aktif", 0.0))

        # PROSES TOP-UP VOUCHER TOKEN BARU
        if token_dibeli > 0.0:
            sisa_kwh_aktif += token_dibeli
            requests.patch(url_total, json={"sisa_kwh_aktif": sisa_kwh_aktif})
            requests.patch(url_pengaturan, json={"token_dibeli": 0.0})
            print(f"🔌 [VOUCHER] Berhasil menambahkan {token_dibeli} kWh ke meteran!")

        # HITUNG DEKREMEN SALDO AKTIF BERDASARKAN BEBAN KONSUMSI DAYA AKTIF (tiap 5 detik)
        daya_skrg = float(res_total.get("daya", 0.0))
        
        if sisa_kwh_aktif > 0.0 and daya_skrg > 0.0:
            # Rumus konversi kWh dari Watt selama interval 5 detik
            pengurangan_kwh = (daya_skrg * 5.0) / 3600000.0
            sisa_kwh_aktif = max(0.0, sisa_kwh_aktif - pengurangan_kwh)
            requests.patch(url_total, json={"sisa_kwh_aktif": sisa_kwh_aktif})

        # MENGHITUNG PERSENTASE SISA KUOTA (0% s/d 100%)
        KAPASITAS_METERAN_MAKS = 100.0
        sisa_kuota = min(100.0, (sisa_kwh_aktif / KAPASITAS_METERAN_MAKS) * 100.0)

        # Patch persentase sisa_kuota ke Firebase
        requests.patch(url_total, json={"sisa_kuota": round(sisa_kuota, 2)})

        # --- LOGIKA PENJADWALAN BATAS DAYA DINAMIS (REVISI DOSEN) ---
        jam_skrg = datetime.now().hour
        # Tentukan blok waktu aktif saat ini
        if 6 <= jam_skrg < 18:
            blok_aktif = "siang"
        elif 18 <= jam_skrg < 24:
            blok_aktif = "malam"
        else:
            blok_aktif = "tidur"

        arus_skrg = float(res_total.get("arus", 0.0))
        tegangan_skrg = float(res_total.get("tegangan", 0.0))
        msg_telegram = ""
        st_fuzzy = "AMAN"
        p_relay = {}

        # FASE KRITIS (sisa_kuota <= 10%)
        if sisa_kuota <= 10.0:
            st_fuzzy = "KRITIS"
            if level_peringatan_terkirim < 6:
                MODE_SISTEM_GLOBAL = "matiin_paksa"
                p_relay = {f"{nama}_lampu": "OFF" for nama in DAFTAR_NAMA_RUANG}
                p_relay.update({f"{nama}_colokan": "OFF" for nama in DAFTAR_NAMA_RUANG})

                eksekusi_instan_ke_firebase(MODE_SISTEM_GLOBAL)

                msg_telegram = f"🚨 <b>FASE KRITIS (MERAH)</b> 🚨\nSisa kuota tinggal <b>{round(sisa_kuota, 2)}%</b> ({round(sisa_kwh_aktif, 3)} kWh)! Sistem mengambil alih dan <b>MEMUTUS LISTRIK</b> otomatis!"
                level_peringatan_terkirim = 6
                status_notif_terakhir = "KRITIS"
            else:
                _, _, p_relay, _ = tentukan_aksi(sisa_kuota, jam_skrg, MODE_SISTEM_GLOBAL)

        # FASE PERINGATAN (11% s/d 30%)
        elif 11.0 <= sisa_kuota <= 30.0:
            st_fuzzy = "PERINGATAN"
            _, _, p_relay, _ = tentukan_aksi(sisa_kuota, jam_skrg, MODE_SISTEM_GLOBAL)

            if sisa_kuota <= 15.0 and level_peringatan_terkirim < 4:
                msg_telegram = f"⚠️ <b>PERINGATAN (LAST)</b> ⚠️\nSisa Kuota menipis ke <b>{round(sisa_kuota, 2)}%</b> ({round(sisa_kwh_aktif, 3)} kWh).\nListrik akan diputus paksa sebentar lagi di bawah 10%!"
                level_peringatan_terkirim = 4
                status_notif_terakhir = "PERINGATAN_LAST"

            elif sisa_kuota <= 25.0 and level_peringatan_terkirim < 2:
                msg_telegram = f"⚠️ <b>PERINGATAN (1)</b> ⚠️\nSisa Kuota: <b>{round(sisa_kuota, 2)}%</b> ({round(sisa_kwh_aktif, 3)} kWh).\nSistem menunggu keputusan user."
                level_peringatan_terkirim = 2
                status_notif_terakhir = "PERINGATAN_1"

        # FASE AMAN (> 30%)
        else:
            level_peringatan_terkirim = 0
            user_sudah_merespon = False
            status_notif_terakhir = "AMAN"

            if MODE_SISTEM_GLOBAL in ["mode_darurat", "matiin_paksa"]:
                if 6 <= jam_skrg < 18:
                    MODE_SISTEM_GLOBAL = "optimasi_siang"
                else:
                    MODE_SISTEM_GLOBAL = "optimasi_malam"

                eksekusi_instan_ke_firebase(MODE_SISTEM_GLOBAL)
                bot_telinga.send_message(
                    CHAT_ID,
                    "✅ <b>SISTEM PULIH!</b>\nSisa kuota kembali aman. Fuzzy telah memulihkan listrik ke mode normal.",
                    parse_mode="HTML",
                )

            _, st_fuzzy_asli, p_relay, _ = tentukan_aksi(sisa_kuota, jam_skrg, MODE_SISTEM_GLOBAL)
            st_fuzzy = st_fuzzy_asli if st_fuzzy_asli != "" else "AMAN"

        # Sinkronisasi ke Website & Firebase
        data_realtime["status_fuzzy"] = st_fuzzy
        data_realtime["sisa_kuota"] = round(sisa_kuota, 2)
        data_realtime["daya"] = daya_skrg
        data_realtime["arus"] = arus_skrg
        data_realtime["tegangan"] = tegangan_skrg

        requests.patch(url_total, json={"status_fuzzy": st_fuzzy})

        # SINKRONISASI JADWAL LIMIT DAYA DAN RELAY RUANGAN
        try:
            url_ruangan_all = "https://aegis2429-default-rtdb.firebaseio.com/ruangan.json"
            res_ruangan = requests.get(url_ruangan_all).json() or {}

            for nama in DAFTAR_NAMA_RUANG:
                url_ruangan = f"https://aegis2429-default-rtdb.firebaseio.com/ruangan/{nama}.json"
                ruang_data = res_ruangan.get(nama, {})
                
                # Ambil jadwal limit dari Firebase, default ke 0 jika kosong
                jadwal = ruang_data.get("jadwal_limit", {"siang": 0, "malam": 0, "tidur": 0})
                limit_daya_aktif = float(jadwal.get(blok_aktif, 0.0))

                data_update = {
                    "status_lampu": True if p_relay.get(f"{nama}_lampu") == "ON" else False,
                    "status_stopkontak": True if p_relay.get(f"{nama}_colokan") == "ON" else False,
                    "limit_daya": limit_daya_aktif # Otomatis mengubah limit aktif ruangan sesuai jam berjalan!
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


def robot_penjaga():
    while True:
        update_sisa_kuota_dan_fuzzy()
        time.sleep(5)


# --- WEB CONTROLLERS ---
@app.route("/", methods=["GET", "POST"])
def login():
    if current_user.is_authenticated:
        return redirect(url_for("dashboard"))
    if request.method == "POST":
        user = User.query.filter_by(username=request.form["username"]).first()
        if user and check_password_hash(user.password, request.form["password"]):
            login_user(user)
            return redirect(url_for("dashboard"))
        flash("Login Gagal!", "danger")
    return render_template("login.html")


@app.route("/dashboard")
@login_required
def dashboard():
    return render_template("dashboard.html", user=current_user)


@app.route("/logout")
@login_required
def logout():
    logout_user()
    return redirect(url_for("login"))


@app.route("/get-data")
@login_required
def get_data():
    try:
        real_daya = data_realtime.get("daya", 0)
        real_tegangan = data_realtime.get("tegangan", 220)

        url_ruangan_fb = "https://aegis2429-default-rtdb.firebaseio.com/ruangan.json"
        res_ruangan = requests.get(url_ruangan_fb).json() or {}

        data_ruangan = []
        for nama in DAFTAR_NAMA_RUANG:
            ruang = res_ruangan.get(nama, {})

            data_ruangan.append(
                {
                    "nama": nama.replace("_", " "),
                    "daya": ruang.get("daya", 0),
                    "tegangan": real_tegangan,
                    "arus": ruang.get("arus", 0),
                    "status": (
                        1
                        if ruang.get("status_lampu") or ruang.get("status_stopkontak")
                        else 0
                    ),
                }
            )

        return jsonify(
            {
                "total_rumah": {
                    "daya": round(real_daya, 1),
                    "tegangan": real_tegangan,
                    "arus": data_realtime.get("arus", 0),
                    "beban": (
                        round((real_daya / MAX_DAYA_RUMAH) * 100)
                        if MAX_DAYA_RUMAH > 0
                        else 0
                    ),
                    "sisa_kuota": data_realtime.get("sisa_kuota", 0),
                    "status_fuzzy": data_realtime.get("status_fuzzy", "AMAN"),
                },
                "ruangan": data_ruangan,
            }
        )
    except Exception as e:
        print(f"❌ Error Dashboard: {e}")
        return jsonify({"error": str(e)}), 500


@app.route("/ubah_saklar", methods=["POST"])
@login_required
def ubah_saklar():
    data = request.get_json()
    ruangan_key = data["ruangan_id"]  # Menggunakan string key ruangan dari website
    jenis = data.get("jenis_perangkat", "status_lampu")
    status_baru = bool(data["status"])

    FIREBASE_URL = "https://aegis2429-default-rtdb.firebaseio.com"
    url_target = f"{FIREBASE_URL}/ruangan/{ruangan_key}.json"

    try:
        if jenis == "status_stopkontak":
            requests.patch(url_target, json={"status_stopkontak": status_baru})
        else:
            requests.patch(url_target, json={"status_lampu": status_baru})

        print(
            f"[FIREBASE] Sukses ubah {jenis} Ruangan {ruangan_key} menjadi {status_baru}"
        )
        return jsonify(
            {"pesan": "Perintah sukses dikirim ke Firebase!", "status": status_baru}
        )
    except Exception as e:
        print(f"[ERROR FIREBASE] {e}")
        return jsonify({"pesan": "Gagal mengirim ke Firebase"}), 500


@app.route("/tambah_ruang", methods=["POST"])
@login_required
def tambah_ruang():
    data = request.json
    nama_ruang = data.get("nama").replace(" ", "_")

    ruangan_baru = {
        "status_lampu": False,
        "status_stopkontak": False,
        "arus": 0.0,
        "daya": 0.0,
        "kwh_ruangan": 0.0,
        "limit_daya": 0,
        "jatah_kuota": 0.0,
    }

    firebase_url = (
        f"https://aegis2429-default-rtdb.firebaseio.com/ruangan/{nama_ruang}.json"
    )
    requests.put(firebase_url, json=ruangan_baru)

    if nama_ruang not in DAFTAR_NAMA_RUANG:
        DAFTAR_NAMA_RUANG.append(nama_ruang)

    return jsonify(
        {"pesan": f"Ruangan '{nama_ruang.replace('_', ' ')}' berhasil ditambahkan!"}
    )


@app.route("/hapus_ruang", methods=["POST"])
@login_required
def hapus_ruang():
    data = request.json
    ruangan_key = data.get("ruangan_id")

    firebase_url = (
        f"https://aegis2429-default-rtdb.firebaseio.com/ruangan/{ruangan_key}.json"
    )
    try:
        requests.delete(firebase_url)
        if ruangan_key in DAFTAR_NAMA_RUANG:
            DAFTAR_NAMA_RUANG.remove(ruangan_key)
        return jsonify(
            {"pesan": f"Ruangan '{ruangan_key.replace('_', ' ')}' berhasil dihapus!"}
        )
    except Exception as e:
        return jsonify({"pesan": f"Gagal menghapus: {str(e)}"}), 400


@app.route("/api/terima_data", methods=["POST"])
def terima_data_esp32():
    global data_realtime
    try:
        data = request.get_json()
        if data:
            v = float(data.get("v", 220))
            i = float(data.get("i", 0))
            p = v * i
            kuota_skrg = float(data.get("sisa_kuota", 0))

            url_total = "https://aegis2429-default-rtdb.firebaseio.com/total_rumah.json"
            requests.patch(
                url_total,
                json={"tegangan": v, "arus": i, "daya": p, "sisa_kuota": kuota_skrg},
            )

            url_riwayat = (
                "https://aegis2429-default-rtdb.firebaseio.com/riwayat_pemakaian.json"
            )
            requests.post(
                url_riwayat,
                json={"waktu": datetime.now().strftime("%H:%M:%S"), "daya": p},
            )

            return jsonify({"status": "success"}), 200
    except Exception as e:
        print(f"❌ Error: {e}")
        return jsonify({"status": "error"}), 500


@app.route("/api/simulasi", methods=["POST"])
def jalankan_simulasi():
    try:
        url_riwayat = (
            "https://aegis2429-default-rtdb.firebaseio.com/riwayat_pemakaian.json"
        )
        res = requests.get(url_riwayat).json()

        if not res:
            return jsonify({"pesan": "Tidak ada data riwayat."}), 400

        records = list(res.values())
        record_terakhir = records[-1]

        daya_simulasi = float(record_terakhir.get("daya", 300.0))
        arus_simulasi = round((daya_simulasi / 220.0), 2)

        url_total = "https://aegis2429-default-rtdb.firebaseio.com/total_rumah.json"
        payload = {
            "daya": daya_simulasi,
            "arus": arus_simulasi,
            "tegangan": 220.0,
            "sisa_kuota": 50.0,
        }
        requests.patch(url_total, json=payload)

        return jsonify({"status": "Simulasi berjalan", "data": payload}), 200
    except Exception as e:
        return jsonify({"status": "Gagal", "error": str(e)}), 500


@app.route("/unduh_laporan")
@login_required
def unduh_laporan():
    rentang = request.args.get("range", "all")
    try:
        url_riwayat = (
            "https://aegis2429-default-rtdb.firebaseio.com/riwayat_pemakaian.json"
        )
        res = requests.get(url_riwayat).json()

        if not res:
            flash("Belum ada data riwayat di Firebase!", "warning")
            return redirect(url_for("dashboard"))

        if isinstance(res, dict):
            df = pd.DataFrame.from_dict(res, orient="index")
        else:
            df = pd.DataFrame(res)

        output = BytesIO()
        df.to_csv(output, index=False)
        output.seek(0)

        nama_file = (
            f"Riwayat_AEGIS_Range_{rentang}_{datetime.now().strftime('%Y-%m-%d')}.csv"
        )
        return send_file(
            output, mimetype="text/csv", as_attachment=True, download_name=nama_file
        )

    except Exception as e:
        print(f"❌ Error Download: {e}")
        return f"Terjadi kesalahan saat download: {e}", 500


@app.route("/generate_dummy", methods=["GET"])
def generate_dummy():
    """
    Rute sekali klik untuk menyuntikkan 8 data riwayat pemakaian realistis ke Firebase
    agar grafik harian di website langsung berbentuk kurva yang sangat rapi.
    """
    url_riwayat = "https://aegis2429-default-rtdb.firebaseio.com/riwayat_pemakaian.json"
    data_dummy = [
        {"daya": 120, "waktu": "08:15:00"},
        {"daya": 95, "waktu": "10:30:00"},
        {"daya": 340, "waktu": "12:00:00"},
        {"daya": 180, "waktu": "14:45:00"},
        {"daya": 220, "waktu": "16:15:00"},
        {"daya": 520, "waktu": "18:00:00"},
        {"daya": 310, "waktu": "20:30:00"},
        {"daya": 85, "waktu": "22:15:00"},
    ]
    try:
        # Hapus data riwayat lama agar tidak menumpuk salah skala
        requests.delete(url_riwayat)

        for d in data_dummy:
            requests.post(url_riwayat, json=d)
        return (
            "<h3>✅ Berhasil menyuntikkan data riwayat pemakaian harian ke Firebase! Silakan buka menu Analisis Pemakaian Daya di website Anda.</h3>",
            200,
        )
    except Exception as e:
        return f"Gagal menyuntikkan data: {str(e)}", 500


# --- BOT TELEGRAM CONTROLLERS ---
MODE_SISTEM_GLOBAL = "optimasi_malam"
bot_telinga = telebot.TeleBot(TELEGRAM_TOKEN)


@bot_telinga.message_handler(commands=["status"])
def handle_status(message):
    global MODE_SISTEM_GLOBAL
    nama_mode = MODE_SISTEM_GLOBAL.replace("_", " ").title()
    teks = (
        f"🛡️ <b>AEGIS STATUS ONLINE</b>\n"
        f"━━━━━━━━━━━━━━━\n"
        f"✅ Firebase Sinkron!\n"
        f"⚙️ Mode: {nama_mode}\n"
        f"📊 Data telah diperbarui otomatis."
    )
    bot_telinga.reply_to(message, teks, parse_mode="HTML")


@bot_telinga.message_handler(commands=["cek_token"])
def handle_token(message):
    global data_realtime
    sisa = data_realtime.get("sisa_kuota", 0)
    bot_telinga.reply_to(
        message, f"🔋 <b>SISA TOKEN:</b> {round(sisa, 2)}%", parse_mode="HTML"
    )


@bot_telinga.message_handler(commands=["nyalakan_semua"])
def handle_on(message):
    global MODE_SISTEM_GLOBAL, user_sudah_merespon
    user_sudah_merespon = True
    MODE_SISTEM_GLOBAL = "semua_nyala"
    eksekusi_instan_ke_firebase(MODE_SISTEM_GLOBAL)
    bot_telinga.reply_to(
        message,
        "💡 <b>SISTEM NYALA:</b> Semua saklar ON dan Dashboard diupdate.",
        parse_mode="HTML",
    )


@bot_telinga.message_handler(commands=["padamkan_semua"])
def handle_off(message):
    global MODE_SISTEM_GLOBAL, user_sudah_merespon
    user_sudah_merespon = True
    MODE_SISTEM_GLOBAL = "matiin_paksa"
    eksekusi_instan_ke_firebase(MODE_SISTEM_GLOBAL)
    bot_telinga.reply_to(
        message,
        "🌑 <b>SISTEM PADAM:</b> Semua saklar OFF dan Dashboard diupdate.",
        parse_mode="HTML",
    )


@bot_telinga.message_handler(commands=["mode_siang"])
def handle_siang(message):
    global MODE_SISTEM_GLOBAL, user_sudah_merespon
    user_sudah_merespon = True
    MODE_SISTEM_GLOBAL = "optimasi_siang"
    eksekusi_instan_ke_firebase(MODE_SISTEM_GLOBAL)
    bot_telinga.reply_to(message, "☀️ <b>MODE SIANG Aktif!</b>", parse_mode="HTML")


@bot_telinga.message_handler(commands=["help"])
def handle_help(message):
    teks = "/status - Cek status\n/cek_token - Cek sisa kuota\n/nyalakan_semua - ON\n/padamkan_semua - OFF\n/mode_siang - Siang\n/mode_malam - Malam"
    bot_telinga.reply_to(message, teks)


def jalankan_bot():
    print("🤖 Bot Telegram AEGIS standby...")
    bot_telinga.polling(none_stop=True, timeout=5)


def init_db():
    with app.app_context():
        db.create_all()
        if not User.query.filter_by(username="admin").first():
            hashed_pw = generate_password_hash("admin123", method="pbkdf2:sha256")
            db.session.add(User(username="admin", password=hashed_pw, role="admin"))
            db.session.commit()


# --- INITIALIZATION RUN ---
# Cek database real-time saat startup pertama kali
try:
    url_total_init = "https://aegis2429-default-rtdb.firebaseio.com/total_rumah.json"
    data_realtime = requests.get(url_total_init).json() or {}
except Exception as e_init:
    print(f"Warning: Gagal inisialisasi awal Firebase: {e_init}")

if __name__ == "__main__":
    init_db()

    # Menjalankan Bot Telegram & Robot Penjaga di thread terpisah
    threading.Thread(target=jalankan_bot, daemon=True).start()
    threading.Thread(target=robot_penjaga, daemon=True).start()

    print("🚀 AEGIS SYSTEM ONLINE & SINKRON!")
    app.run(host="0.0.0.0", port=5000, debug=True, use_reloader=False)