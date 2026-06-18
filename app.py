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

from logika_kontrol import tentukan_aksi

# --- KONFIGURASI AEGIS ---
BROKER = "broker.hivemq.com"
PORT = 1883
TOPIC_RELAY = "aegis_energy/kontrol_relay"

TELEGRAM_TOKEN = "8266695014:AAHEhn-oXQNct-L3x2ulkVq8xwFhK5l9OtA"
CHAT_ID = "1374058846"
bot_telinga = telebot.TeleBot(TELEGRAM_TOKEN) # Pindah ke atas agar aman

BATAS_DAYA_BAHAYA = 800
MAX_DAYA_RUMAH = 900
TARIF_PER_KWH = 1444.70

# --- VARIABEL MEMORI (THRESHOLD) ---
level_peringatan_terkirim = 0
user_sudah_merespon = False
status_notif_terakhir = "AMAN"
hari_terakhir_reset = datetime.now().day # Melacak hari untuk reset tengah malam

DAFTAR_NAMA_RUANG = [
    "Kamar_Yu_Gita",
    "Kamar_Linggar",
    "Kamar_Yu_Anes",
    "Ruang_MesinCuci",
    "Tempat_Jemuran",
]

app = Flask(__name__)
app.config["SECRET_KEY"] = "kuncirahasiaaegis2024"
app.config["SQLALCHEMY_DATABASE_URI"] = "sqlite:///users.db"
app.config["SQLALCHEMY_TRACK_MODIFICATIONS"] = False

db = SQLAlchemy(app)
login_manager = LoginManager()
login_manager.init_app(app)
login_manager.login_view = "login"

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

        # Tarik akumulator pemakaian hari ini dari Firebase
        pemakaian_hari_ini = float(data_web.get("pemakaian_hari_ini", 0.0)) if data_web else 0.0

        # Ambil nilai sisa_kwh_aktif
        sisa_kwh_aktif = float(data_web.get("sisa_kwh_aktif", 0.0)) if data_web else 0.0

        # Jalankan Logika Fuzzy + Budgeting
        angka_fuzzy, teks_status, aksi_relay, _ = tentukan_aksi(sisa_kwh_aktif, waktu, mode_baru, pemakaian_hari_ini)

        paket_mqtt = {
            "nilai_fuzzy": round(angka_fuzzy, 2),
            "status_teks": teks_status,
            "perintah_relay": aksi_relay,
            "mode_sistem": mode_baru,
        }
        try:
            client_mqtt = mqtt.Client(mqtt.CallbackAPIVersion.VERSION2)
            client_mqtt.connect(BROKER, PORT, 60)
            client_mqtt.publish(TOPIC_RELAY, json.dumps(paket_mqtt))
            client_mqtt.disconnect()
            print(f"🚀 [MQTT] Perintah {mode_baru} berhasil dikirim ke alat!")
        except Exception as e_mqtt:
            print(f"⚠️ Gagal kirim MQTT: {e_mqtt}")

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
    global level_peringatan_terkirim, user_sudah_merespon, hari_terakhir_reset

    try:
        url_total = "https://aegis2429-default-rtdb.firebaseio.com/total_rumah.json"
        url_pengaturan = "https://aegis2429-default-rtdb.firebaseio.com/pengaturan.json"

        res_total = requests.get(url_total).json() or {}
        res_pengaturan = requests.get(url_pengaturan).json() or {}

        # SINKRONISASI: Baca mode aktif dari Firebase agar sinkron dengan perintah Telegram
        MODE_SISTEM_GLOBAL = res_total.get("mode_sistem", "optimasi_malam")

        token_dibeli = float(res_pengaturan.get("token_dibeli", 0.0))
        sisa_kwh_aktif = float(res_total.get("sisa_kwh_aktif", 0.0))
        pemakaian_hari_ini = float(res_total.get("pemakaian_hari_ini", 0.0))

        # =========================================================================
        # REVISI DOSEN: LOGIKA RESET AKUMULATOR HARIAN SETIAP JAM 00:00 (TENGAH MALAM)
        # =========================================================================
        hari_sekarang = datetime.now().day
        if hari_sekarang != hari_terakhir_reset:
            pemakaian_hari_ini = 0.0
            requests.patch(url_total, json={"pemakaian_hari_ini": 0.0})
            hari_terakhir_reset = hari_sekarang
            print("🕛 [MIDNIGHT RESET] Akumulator pemakaian hari ini berhasil di-reset ke 0.0 kWh!")

        if token_dibeli > 0.0:
            sisa_kwh_aktif += token_dibeli
            requests.patch(url_total, json={"sisa_kwh_aktif": sisa_kwh_aktif})
            requests.patch(url_pengaturan, json={"token_dibeli": 0.0})
            print(f"🔌 [VOUCHER] Berhasil menambahkan {token_dibeli} kWh ke meteran!")

        daya_skrg = float(res_total.get("daya", 0.0))

        if sisa_kwh_aktif > 0.0 and daya_skrg > 0.0:
            pengurangan_kwh = (daya_skrg * 5.0) / 3600000.0
            sisa_kwh_aktif = max(0.0, sisa_kwh_aktif - pengurangan_kwh)
            
            # Tambahkan konsumsi 5 detik ke akumulator harian
            pemakaian_hari_ini = max(0.0, pemakaian_hari_ini + pengurangan_kwh)
            
            requests.patch(url_total, json={
                "sisa_kwh_aktif": sisa_kwh_aktif,
                "pemakaian_hari_ini": pemakaian_hari_ini
            })

        KAPASITAS_METERAN_MAKS = 100.0
        sisa_kuota = min(100.0, (sisa_kwh_aktif / KAPASITAS_METERAN_MAKS) * 100.0)

        # DEBUG: Cetak status aktif di terminal Flask
        print(f"📊 [DEBUG FLASK] Mode Terbaca dari Firebase: '{MODE_SISTEM_GLOBAL}' | Kuota: {round(sisa_kuota, 2)}% | Hari Ini: {round(pemakaian_hari_ini, 4)} kWh")

        requests.patch(url_total, json={"sisa_kuota": round(sisa_kuota, 2)})

        jam_skrg = datetime.now().hour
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
                _, _, p_relay, _ = tentukan_aksi(sisa_kwh_aktif, jam_skrg, MODE_SISTEM_GLOBAL, pemakaian_hari_ini)

        elif 11.0 <= sisa_kuota <= 30.0:
            st_fuzzy = "PERINGATAN"
            _, _, p_relay, _ = tentukan_aksi(sisa_kwh_aktif, jam_skrg, MODE_SISTEM_GLOBAL, pemakaian_hari_ini)

            if sisa_kuota <= 15.0 and level_peringatan_terkirim < 4:
                msg_telegram = f"⚠️ <b>PERINGATAN (LAST)</b> ⚠️\nSisa Kuota menipis ke <b>{round(sisa_kuota, 2)}%</b> ({round(sisa_kwh_aktif, 3)} kWh).\nListrik akan diputus paksa sebentar lagi di bawah 10%!"
                level_peringatan_terkirim = 4
                status_notif_terakhir = "PERINGATAN_LAST"

            elif sisa_kuota <= 25.0 and level_peringatan_terkirim < 2:
                msg_telegram = f"⚠️ <b>PERINGATAN (1)</b> ⚠️\nSisa Kuota: <b>{round(sisa_kuota, 2)}%</b> ({round(sisa_kwh_aktif, 3)} kWh).\nSistem menunggu keputusan user."
                level_peringatan_terkirim = 2
                status_notif_terakhir = "PERINGATAN_1"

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

                # PERBAIKAN: Bungkus dengan try-except agar tidak menghentikan perulangan latar belakang
                try:
                    bot_telinga.send_message(
                        CHAT_ID,
                        "✅ <b>SISTEM PULIH!</b>\nSisa kuota kembali aman. Fuzzy telah memulihkan listrik ke mode normal.",
                        parse_mode="HTML",
                    )
                except Exception as e_pulih:
                    print(f"⚠️ Gagal kirim Telegram Pulih: {e_pulih}")

            _, st_fuzzy_asli, p_relay, _ = tentukan_aksi(sisa_kwh_aktif, jam_skrg, MODE_SISTEM_GLOBAL, pemakaian_hari_ini)
            st_fuzzy = st_fuzzy_asli if st_fuzzy_asli != "" else "AMAN"

        data_realtime["status_fuzzy"] = st_fuzzy
        data_realtime["sisa_kuota"] = round(sisa_kuota, 2)
        data_realtime["daya"] = daya_skrg
        data_realtime["arus"] = arus_skrg
        data_realtime["tegangan"] = tegangan_skrg

        requests.patch(url_total, json={"status_fuzzy": st_fuzzy})

        url_ruangan_all = "https://aegis2429-default-rtdb.firebaseio.com/ruangan.json"
        res_ruangan = requests.get(url_ruangan_all).json() or {}

        for nama in DAFTAR_NAMA_RUANG:
            url_ruangan = (
                f"https://aegis2429-default-rtdb.firebaseio.com/ruangan/{nama}.json"
            )
            ruang_data = res_ruangan.get(nama, {})

            jadwal = ruang_data.get(
                "jadwal_limit", {"siang": 0, "malam": 0, "tidur": 0}
            )
            limit_daya_aktif = float(jadwal.get(blok_aktif, 0.0))

            # MANUAL MODE (diemin_aja): Jangan timpa status saklar, cukup update limit_daya!
            if MODE_SISTEM_GLOBAL == "diemin_aja":
                data_update = {
                    "limit_daya": limit_daya_aktif,
                }
            else:
                data_update = {
                    "status_lampu": True if p_relay.get(f"{nama}_lampu") == "ON" else False,
                    "status_stopkontak": (
                        True if p_relay.get(f"{nama}_colokan") == "ON" else False
                    ),
                    "limit_daya": limit_daya_aktif,
                }
            requests.patch(url_ruangan, json=data_update)

        if msg_telegram != "":
            try:
                bot_telinga.send_message(CHAT_ID, msg_telegram, parse_mode="HTML")
            except Exception as e_tele:
                print(f"⚠️ Gagal kirim Telegram: {e_tele}")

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


@app.route("/ubah_mode", methods=["POST"])
@login_required
def ubah_mode():
    data = request.get_json()
    mode_baru = data.get("mode")
    try:
        requests.patch(
            "https://aegis2429-default-rtdb.firebaseio.com/total_rumah.json",
            json={"mode_sistem": mode_baru},
        )
        return jsonify({"pesan": f"Mode berhasil diubah ke {mode_baru}!"})
    except Exception as e:
        print(f"❌ Gagal ubah mode via Web: {e}")
        return jsonify({"pesan": "Gagal mengirim ke Firebase"}), 500

@app.route("/ubah_saklar", methods=["POST"])
@login_required
def ubah_saklar():
    data = request.get_json()
    ruangan_key = data["ruangan_id"]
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
def html_hapus_ruang():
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
        requests.delete(url_riwayat)
        for d in data_dummy:
            requests.post(url_riwayat, json=d)
        return (
            "<h3>✅ Berhasil menyuntikkan data riwayat pemakaian harian ke Firebase! Silakan buka menu Analisis Pemakaian Daya di website Anda.</h3>",
            200,
        )
    except Exception as e:
        return f"Gagal menyuntikkan data: {str(e)}", 500


def init_db():
    with app.app_context():
        db.create_all()
        if not User.query.filter_by(username="admin").first():
            hashed_pw = generate_password_hash("admin123", method="pbkdf2:sha256")
            db.session.add(User(username="admin", password=hashed_pw, role="admin"))
            db.session.commit()


if __name__ == "__main__":
    init_db()
    threading.Thread(target=robot_penjaga, daemon=True).start()

    print("🚀 AEGIS SYSTEM ONLINE & SINKRON!")
    app.run(host="0.0.0.0", port=5000, debug=True, use_reloader=False)