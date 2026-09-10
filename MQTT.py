import json
import paho.mqtt.client as mqtt
import telebot
import threading
import requests
import time
from datetime import datetime
from app import TARIF_PER_KWH
from logika_kontrol import tentukan_aksi


# KONFIGURASI SISTEM

TOKEN_BOT = "8266695014:AAHEhn-oXQNct-L3x2ulkVq8xwFhK5l9OtA"
CHAT_ID = "1374058846"
bot = telebot.TeleBot(TOKEN_BOT)

BROKER = "broker.hivemq.com"
PORT = 1883
TOPIC_SENSOR = "aegis_energy/sensor_esp32"
TOPIC_RELAY = "aegis_energy/kontrol_relay"

# Variabel Global untuk menyimpan memori
data_terakhir = {
    "sisa_kuota": 0,
    "waktu_sekarang": 0,
    "status": "Belum ada data",
    "nilai_fuzzy": 0,
    "perintah_relay": {},
}

mode_sistem = "optimasi_malam"  # Mode bawaan saat pertama kali nyala

# LOGIKA TELEGRAM (KOKI 1 - MANDIRI & FLEKSIBEL)

# Fungsi Pembantu 1: Narik data langsung dari Website/Firebase
def ambil_data_website():
    try:
        url = "https://aegis2429-default-rtdb.firebaseio.com/total_rumah.json"
        respon = requests.get(url)
        data = respon.json()
        kuota = data.get("sisa_kuota", 0) if data else 0
        waktu = (
            data.get("waktu_sekarang", datetime.now().hour)
            if data
            else datetime.now().hour
        )
        return kuota, waktu
    except Exception as e:
        print(f"❌ Gagal akses Firebase: {e}")
        return data_terakhir.get("sisa_kuota", 0), 12


def eksekusi_instan(mode_baru):
    global mode_sistem
    mode_sistem = mode_baru

    kuota, waktu = ambil_data_website()

    # =====================================================================
    # ---> REVISI ANTI-TIMPA: PAGAR PENGAMAN KHUSUS MODE MANUAL <---
    # Kalau lagi mode "diemin_aja", stop sampai sini! Ambil data dari 
    # Firebase aja, JANGAN jalankan Fuzzy dan JANGAN nembak MQTT.
    # =====================================================================
    if mode_baru == "diemin_aja":
        url_ruangan_fb = "https://aegis2429-default-rtdb.firebaseio.com/ruangan.json"
        try:
            res_ruangan = requests.get(url_ruangan_fb).json() or {}
        except:
            res_ruangan = {}
            
        aksi_relay = {}
        for nama in ["Ruangan_0", "Ruangan_1", "Ruangan_2", "Ruangan_3", "Ruangan_4"]:
            ruang = res_ruangan.get(nama, {})
            aksi_relay[f"{nama}_lampu"] = "ON" if ruang.get("status_lampu") else "OFF"
            aksi_relay[f"{nama}_colokan"] = "ON" if ruang.get("status_stopkontak") else "OFF"
        
        # Langsung keluar dari fungsi! Balikin status murni dari Web.
        return 0.0, "MANUAL (DIEMIN AJA)", aksi_relay, "Mode Manual Aktif."
    # =====================================================================


    # Otak Fuzzy bekerja (Hanya jalan kalau modenya BUKAN diemin_aja)
    angka_fuzzy, teks_status, aksi_relay, pesan_tele = tentukan_aksi(
        kuota, waktu, mode_sistem
    )

    # TEMBAK KE HARDWARE (VIA MQTT)
    # Tetap kirim ON/OFF untuk ESP32 karena hardware biasanya baca teks
    paket_instan = {
        "nilai_fuzzy": round(angka_fuzzy, 2),
        "status_teks": teks_status,
        "perintah_relay": aksi_relay,
        "mode_sistem": mode_sistem,
    }
    try:
        client_instan = mqtt.Client(mqtt.CallbackAPIVersion.VERSION2)
        client_instan.connect(BROKER, PORT, 60)
        client_instan.publish(TOPIC_RELAY, json.dumps(paket_instan))
        client_instan.disconnect()
    except:
        pass

    # TEMBAK KE WEBSITE (VIA FIREBASE) - VERSI NAMA KE NOMOR
    try:
        # REVISI DOSEN: Menggunakan Ruangan_0 sampai Ruangan_4
        DAFTAR_NAMA_RUANG = [
            "Ruangan_0",  # Eks Kamar Yu Gita
            "Ruangan_1",  # Eks Kamar Linggar
            "Ruangan_2",  # Eks Kamar Yu Anes
            "Ruangan_3",  # Eks Ruang Mesin Cuci
            "Ruangan_4",  # Eks Tempat Jemuran
        ]

        # Loop pakai enumerate biar dapat nomor index (i) dan nama ruangannya
        for i, nama in enumerate(DAFTAR_NAMA_RUANG):
            url_ruangan = f"https://aegis2429-default-rtdb.firebaseio.com/ruangan/{nama}.json"

            # Ambil status dari aksi_relay pakai NAMA ASLI (Biar nyambung sama Fuzzy)
            lampu_bool = True if aksi_relay.get(f"{nama}_lampu") == "ON" else False
            colokan_bool = True if aksi_relay.get(f"{nama}_colokan") == "ON" else False

            data_update = {
                "status_lampu": lampu_bool,
                "status_stopkontak": colokan_bool,
            }
            requests.patch(url_ruangan, json=data_update)

        print("✅ [KILAT] Saklar Website Berhasil Update Pakai Format Nama Baru!")
    except Exception as e:
        print(f"⚠️ Gagal update website: {e}")

    return angka_fuzzy, teks_status, aksi_relay, pesan_tele


@bot.message_handler(commands=["status"])
def cek_status(message):
    print(f"📥 [TELEGRAM] Membaca Firebase untuk status...")
    kuota, waktu = ambil_data_website()
    _, _, teks_status, _ = eksekusi_instan(mode_sistem)
    mode_rapi = mode_sistem.replace("_", " ").title()

    teks = (
        f"🏠 <b>STATUS RUMAH (SINKRON WEB)</b>\n\n"
        f"🔋 Sisa Kuota: <b>{kuota}%</b>\n"
        f"⏰ Jam Sistem: {waktu}:00\n"
        f"📊 Status Fuzzy: {teks_status}\n"
        f"⚙️ Mode Aktif: {mode_rapi}"
    )
    bot.reply_to(message, teks, parse_mode="HTML")


@bot.message_handler(commands=["tagihan"])
def estimasi_tagihan(message):
    kuota, _ = ambil_data_website()
    estimasi_rupiah = kuota * 1500
    teks = (
        f"💰 <b>ESTIMASI SALDO LISTRIK</b>\n\n"
        f"Berdasarkan sisa kuota Web ({kuota}%), saldo token Anda:\n"
        f"<b>Rp {estimasi_rupiah:,.0f}</b>"
    )
    bot.reply_to(message, teks, parse_mode="HTML")


@bot.message_handler(commands=["cek_ruangan"])
def cek_ruangan(message):
    print(f"📥 [TELEGRAM] Menjalankan Fuzzy kilat untuk cek ruangan...")
    _, _, relay, _ = eksekusi_instan(mode_sistem)

    DAFTAR_NAMA_RUANG = [
        "Ruangan_0",  
        "Ruangan_1",  
        "Ruangan_2",  
        "Ruangan_3",  
        "Ruangan_4",  
    ]

    teks = "🚪 <b>STATUS RUANGAN TERKINI</b>\n\n"
    for nama in DAFTAR_NAMA_RUANG:
        nama_rapi = nama.replace("_", " ")
        lampu = relay.get(f"{nama}_lampu", "OFF")
        colokan = relay.get(f"{nama}_colokan", "OFF")
        teks += f"🔹 {nama_rapi} [Lampu: {lampu}, Colokan: {colokan}]\n"
    bot.reply_to(message, teks, parse_mode="HTML")


@bot.message_handler(
    commands=[
        "nyalakan_semua",
        "padamkan_semua",
        "mode_siang",
        "mode_malam",
        "mode_darurat",
    ]
)
def kontrol_mode(message):
    perintah = message.text.replace("/", "")

    # Terjemahkan ketikan user jadi mode sistem
    if "nyalakan" in perintah:
        mode_baru = "open_loop"
    elif "padamkan" in perintah:
        mode_baru = "matiin_paksa"
    elif "siang" in perintah:
        mode_baru = "optimasi_siang"
    elif "malam" in perintah:
        mode_baru = "optimasi_malam"
    elif "darurat" in perintah:
        mode_baru = "matiin_paksa"
    else:
        mode_baru = mode_sistem

    # EKSEKUSI LANGSUNG!
    _, status, aksi_relay, _ = eksekusi_instan(mode_baru)

    mode_rapi = mode_baru.replace("_", " ").title()
    teks = (
        f"⚡ <b>PERINTAH {mode_rapi.upper()} DIEKSEKUSI!</b>\n\n"
        f"Sistem langsung mengambil alih komando dari Cloud.\n"
        f"Status Sistem: <b>{status}</b>"
    )
    bot.reply_to(message, teks, parse_mode="HTML")


@bot.message_handler(commands=["help", "bantuan"])
def kirim_bantuan(message):
    nama_user = message.from_user.first_name
    teks = (
        f"🤖 <b>PANDUAN BOT AEGIS ENERGY</b>\n\n"
        f"Hallo {nama_user}! Sistem sekarang tersinkronisasi penuh dengan Website.\n\n"
        "<b>1. Monitoring Realtime</b>\n"
        "/status - Cek Kuota di Firebase\n"
        "/tagihan - Cek Sisa Rupiah\n"
        "/cek_ruangan - Cek Relay saat ini\n\n"
        "<b>2. Kendali Instan (Tanpa Nunggu Alat)</b>\n"
        "/nyalakan_semua - Paksa nyala semua\n"
        "/padamkan_semua - Paksa mati semua\n"
        "/mode_siang - Aktifkan mode siang\n"
        "/mode_malam - Aktifkan mode malam\n"
        "/mode_darurat - Eksekusi mode krisis"
    )
    bot.reply_to(message, teks, parse_mode="HTML")

# LOGIKA MQTT (KOKI 2 - DAPUR ESP32)

def saat_terhubung(client, userdata, flags, rc, properties=None):  # Ditambah properties
    print(f"✅ Berhasil terhubung ke Jembatan MQTT (Kode: {rc})")
    client.subscribe(TOPIC_SENSOR)
    print(f"🎧 Mendengarkan pesan dari ESP32 di topik: {TOPIC_SENSOR}")


def saat_pesan_diterima(client, userdata, msg):
    try:
        waktu_terima = datetime.now().strftime("%H:%M:%S.%f")[:-3]
        print("=========================================")
        print(f"[{waktu_terima}] [INFO] Paket MQTT DITERIMA!")
        print("=========================================")
        
# URUTAN NAMA RUANGAN (REVISI DOSEN)
        DAFTAR_NAMA_RUANG = [
            "Ruangan_0",  
            "Ruangan_1",  
            "Ruangan_2",  
            "Ruangan_3",  
            "Ruangan_4",  
        ]

        # Ambil data dari ESP32 Linggar
        payload = json.loads(msg.payload.decode())
        v = payload.get("tegangan", 220)
        i = payload.get("arus", 0)
        p = payload.get("daya", 0)
        kwh_skrg = payload.get("kwh", 0)

# Ambil sisa kuota asli (Bisa dari ESP32 atau tarik dari Firebase)
        url_total = "https://aegis2429-default-rtdb.firebaseio.com/total_rumah.json"
        res_total = requests.get(url_total).json()
        kuota_asli = float(res_total.get("sisa_kuota", 0)) if res_total else 100.0

        # ---> REVISI 1: BACA MODE SISTEM TERBARU DARI FIREBASE <---
        global mode_sistem
        mode_sistem = res_total.get("mode_sistem", mode_sistem)

        # Hitung Fuzzy Logic (Otak AEGIS)
        jam_sekarang = datetime.now().hour
        angka_status, teks_status, perintah_relay, pesan_tele = tentukan_aksi(
            kuota_asli, jam_sekarang, mode_sistem
        )

        # UPDATE TOTAL RUMAH (Biar V, I, P masuk ke Firebase!)
        requests.patch(
            url_total,
            json={
                "status_fuzzy": teks_status,
                "beban": round((p / 900) * 100, 1),
                "tegangan": v,
                "arus": i,
                "daya": p
            },
        )

        # ---> REVISI 2: PAGAR PENGAMAN MODE MANUAL <---
        # AI hanya kirim balik status ke alat KALAU modenya BUKAN manual!
#        if mode_sistem != "diemin_aja":
#            paket_balasan = {
#                "status_teks": teks_status,
#                "perintah_relay": perintah_relay
#            }
#            client.publish(TOPIC_RELAY, json.dumps(paket_balasan))

        # Notifikasi Telegram (Hanya jika KRITIS)
        if teks_status in ["KRITIS", "SANGAT KRITIS"]:
            bot.send_message(
                CHAT_ID, f"⚠️ *PERINGATAN:* {pesan_tele}", parse_mode="Markdown"
            )

        # Notifikasi Terminal
        persen_beban = round((p / 900) * 100, 1)
        print(f"✅ Data Terproses: {teks_status} | Mode: {mode_sistem} | Beban: {persen_beban}%")

    except Exception as e:
        print(f"❌ Gagal memproses pesan MQTT: {e}")



# MESIN UTAMA (MENJALANKAN KEDUA KOKI BERSAMAAN)



def jalankan_mqtt():
    try:
        # Inisialisasi client MQTT dengan Callback API versi 1 (standar paho-mqtt lama/baru)
        client = mqtt.Client(mqtt.CallbackAPIVersion.VERSION2)
        client.on_connect = saat_terhubung
        client.on_message = saat_pesan_diterima

        print("🔌 Menghubungkan ke Broker HiveMQ...")
        client.connect(BROKER, PORT, 60)

        # loop_forever() membuat koneksi terus standby mendengarkan data dari ESP32
        client.loop_forever()
    except Exception as e:
        print(f"❌ [MQTT] Gagal menjalankan loop MQTT: {e}")


if __name__ == "__main__":
    print("🚀 Aegis Energy System (Multi-thread) Started...")

    # Koki 2 disuruh kerja di background (Daemon Thread)
    thread_mqtt = threading.Thread(target=jalankan_mqtt, daemon=True)
    thread_mqtt.start()

    # Koki 1 disuruh kerja di kasir (Main Thread - Telinga Bot)
    print("🤖 Bot Telegram Siap Menerima Perintah!")
    while True:
        try:
            bot.polling(none_stop=True, timeout=60, long_polling_timeout=60)
        except Exception as e:
            print(f"⚠️ Koneksi Telegram terganggu, mencoba menghubungkan kembali... ({e})")
            time.sleep(5)

@bot.message_handler(commands=["pemakaian"])
def handle_pemakaian(message):
    print(f"📥 [TELEGRAM] Membaca Firebase untuk pemakaian harian...")
    # Ambil data pemakaian hari ini dari Firebase
    url_total = "https://aegis2429-default-rtdb.firebaseio.com/total_rumah.json"
    try:
        res = requests.get(url_total).json() or {}
        spent_today = float(res.get("pemakaian_hari_ini", 0.0))
        cost_today = spent_today * TARIF_PER_KWH
        teks = (
            f"📊 <b>KONSUMSI LISTRIK HARI INI</b>\n\n"
            f"🔌 Terpakai: <b>{spent_today:.4f} kWh</b>\n"
            f"💸 Estimasi Biaya: <b>Rp {cost_today:,.2f}</b>\n"
            f"🔋 Sisa Saldo: {round(res.get('sisa_kuota', 0), 2)}%"
        )
        bot.reply_to(message, teks, parse_mode="HTML")
    except Exception as e:
        bot.reply_to(message, f"⚠️ Gagal menarik data pemakaian: {e}")