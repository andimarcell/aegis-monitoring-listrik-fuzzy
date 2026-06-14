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

    # Otak Fuzzy bekerja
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
        # Daftar nama ruangan urut sesuai dengan index Firebase (0 sampai 4)
        DAFTAR_NAMA_RUANG = [
            "Kamar_Linggar",  # Ini akan jadi Index 0
            "Kamar_Yu_Anes",  # Ini akan jadi Index 1
            "Kamar_Yu_Gita",  # Ini akan jadi Index 2
            "Ruang_MesinCuci",  # Ini akan jadi Index 3
            "Tempat_Jemuran",  # Ini akan jadi Index 4
        ]

        # Loop pakai enumerate biar dapat nomor index (i) dan nama ruangannya
        for i, nama in enumerate(DAFTAR_NAMA_RUANG):
            url_ruangan = (
                f"https://aegis2429-default-rtdb.firebaseio.com/ruangan/{nama}.json"
            )

            # Ambil status dari aksi_relay pakai NAMA ASLI (Biar nyambung sama Fuzzy)
            lampu_bool = True if aksi_relay.get(f"{nama}_lampu") == "ON" else False
            colokan_bool = True if aksi_relay.get(f"{nama}_colokan") == "ON" else False

            # Kirim dengan nama variabel status_lampu & status_stopkontak sesuai Firebase
            data_update = {
                "status_lampu": lampu_bool,
                "status_stopkontak": colokan_bool,
            }

            requests.patch(url_ruangan, json=data_update)

        print("✅ [KILAT] Saklar Website Berhasil Update Pakai Format Nama!")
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
        "Kamar_Yu_Gita",  # Index 0
        "Kamar_Linggar",  # Index 1
        "Kamar_Yu_Anes",  # Index 2
        "Ruang_MesinCuci",  # Index 3
        "Tempat_Jemuran",  # Index 4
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
    _, _, status, _ = eksekusi_instan(mode_baru)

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
        # URUTAN NAMA RUANGAN (SINKRON DENGAN APP.PY & LINGGAR)
        DAFTAR_NAMA_RUANG = [
            "Kamar_Yu_Gita",    # Index 0
            "Kamar_Linggar",    # Index 1
            "Kamar_Yu_Anes",    # Index 2
            "Ruang_MesinCuci",  # Index 3
            "Tempat_Jemuran",   # Index 4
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

        # Hitung Fuzzy Logic (Otak AEGIS)
        jam_sekarang = datetime.now().hour
        angka_status, teks_status, perintah_relay, pesan_tele = tentukan_aksi(
            kuota_asli, jam_sekarang, mode_sistem
        )

        # UPDATE TOTAL RUMAH (PATH SESUAI REQUEST LINGGAR)
        # Kita hanya update status fuzzy & beban, biarkan V, I, P diupdate ESP32
        requests.patch(
            url_total,
            json={
                "status_fuzzy": teks_status,
                "beban": round((p / 900) * 100, 1),  # Hitung beban real-time
            },
        )

        # UPDATE STATUS RELAY PER RUANGAN (BIAR WEB & ALAT SINKRON)
        for idx, nama in enumerate(DAFTAR_NAMA_RUANG):
            url_ruangan = (
                f"https://aegis2429-default-rtdb.firebaseio.com/ruangan/{nama}.json"
            )

            # Cek perintah dari Fuzzy (perintah_relay) menggunakan nama asli
            status_update = {
                "status_lampu": (
                    True if perintah_relay.get(f"{nama}_lampu") == "ON" else False
                ),
                "status_stopkontak": (
                    True if perintah_relay.get(f"{nama}_colokan") == "ON" else False
                ),
            }
            requests.patch(url_ruangan, json=status_update)

        # Kirim Perintah Balik ke ESP32 via MQTT (Opsional)
        client.publish(TOPIC_RELAY, json.dumps(perintah_relay))

        # Notifikasi Telegram (Hanya jika KRITIS)
        if teks_status in ["KRITIS", "SANGAT KRITIS"]:
            bot.send_message(
                CHAT_ID, f"⚠️ *PERINGATAN:* {pesan_tele}", parse_mode="Markdown"
            )

        # Notifikasi Telegram (Hanya jika KRITIS)
        persen_beban = round((p / 900) * 100, 1)
        print(f"✅ Data Terproses: {teks_status} | Beban: {persen_beban}%")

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