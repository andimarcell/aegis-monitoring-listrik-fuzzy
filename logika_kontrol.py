from fuzzy_engine import hitung_status_fuzzy as hitung_fuzzy

def tentukan_aksi(sisa_kwh_aktif, jam_sekarang, pilihan_mode="optimasi_malam", pemakaian_hari_ini=0.0):
    # Mengonversi kWh aktif kembali menjadi persentase kuota (0-100%)
    KAPASITAS_METERAN_MAKS = 100.0
    kuota_sekarang = min(100.0, (sisa_kwh_aktif / KAPASITAS_METERAN_MAKS) * 100.0)
    
    angka_status = hitung_fuzzy(kuota_sekarang, jam_sekarang)
    
    # 1. INISIALISASI 5 RUANGAN DENGAN NAMA BARU
    daftar_ruangan = ["Ruangan_0", "Ruangan_1", "Ruangan_2", "Ruangan_3", "Ruangan_4"]
    
    # --- A. EKSEKUSI MUTLAK (MANUAL DARI TELEGRAM) ---
    if pilihan_mode == "matiin_paksa" or pilihan_mode == "mode_darurat":
        perintah_relay = {}
        for nama in daftar_ruangan:
            perintah_relay[f"{nama}_lampu"] = "OFF"
            perintah_relay[f"{nama}_colokan"] = "OFF"
        return angka_status, "MATI TOTAL", perintah_relay, "🌑 MATI TOTAL: Semua dimatikan paksa."
        
    if pilihan_mode == "open_loop":
        perintah_relay = {}
        for nama in daftar_ruangan:
            perintah_relay[f"{nama}_lampu"] = "ON"
            perintah_relay[f"{nama}_colokan"] = "ON"
        return angka_status, "OPEN LOOP", perintah_relay, "⚡ OPEN LOOP: Semua dinyalakan paksa."

    # --- B. PENENTUAN STATUS FUZZY & BUDGET HARIAN ---
    if angka_status >= 37.5:
        status_teks = "AMAN"
    elif 17.5 <= angka_status < 37.5:
        status_teks = "WASPADA"
    elif 7.5 <= angka_status < 17.5:
        status_teks = "KRITIS"
    else:
        status_teks = "SANGAT KRITIS"

    SISA_HARI_SIKLUS = 10.0
    jatah_harian_kwh = max(0.5, sisa_kwh_aktif / SISA_HARI_SIKLUS) 
    apakah_over_budget = pemakaian_hari_ini > jatah_harian_kwh
    status_diintervensi = False

    if status_teks == "AMAN" and apakah_over_budget:
        status_teks = "WASPADA"
        status_diintervensi = True

    # --- C. LAPISAN 1: INISIALISASI DASAR (SEMUA ON) ---
    perintah_relay = {}
    for nama in daftar_ruangan:
        perintah_relay[f"{nama}_lampu"] = "ON"
        perintah_relay[f"{nama}_colokan"] = "ON"

    # --- D & E. LAPISAN LOGIKA GABUNGAN (JADWAL + STATUS FUZZY) ---
    pesan_mode = ""
    pesan_kritis = ""

    if pilihan_mode == "optimasi_siang":
        if 6 <= jam_sekarang <= 17:
            # 1. OPTIMASI SIANG (Waktu Siang: Berat)
            pesan_mode = "Optimasi Siang (Waktu Siang)"
            if status_teks == "AMAN":
                pass # Semua tetap ON (Bawaan Lapisan 1)
            elif status_teks == "WASPADA":
                for nama in ["Ruangan_0", "Ruangan_1", "Ruangan_4"]:
                    perintah_relay[f"{nama}_lampu"] = "OFF"
            elif status_teks == "KRITIS":
                for nama in ["Ruangan_0", "Ruangan_1", "Ruangan_4"]:
                    perintah_relay[f"{nama}_lampu"] = "OFF"
                    perintah_relay[f"{nama}_colokan"] = "OFF"
                perintah_relay["Ruangan_2_lampu"] = "OFF" # Sesuai kesepakatan: Ruang 2 Colokan ON, Lampu OFF
                pesan_kritis = "🟠 KRITIS: Load shedding sebagian dieksekusi!"
            elif status_teks == "SANGAT KRITIS":
                for nama in ["Ruangan_0", "Ruangan_1", "Ruangan_2", "Ruangan_4"]:
                    perintah_relay[f"{nama}_lampu"] = "OFF"
                    perintah_relay[f"{nama}_colokan"] = "OFF"
                pesan_kritis = "🔴 SANGAT KRITIS: Semua OFF kecuali Ruangan 3!"

        else:
            # 2. OPTIMASI SIANG (Waktu Malam: Irit)
            pesan_mode = "Optimasi Siang (Waktu Malam)"
            if status_teks == "AMAN":
                pass # Semua tetap ON
            elif status_teks == "WASPADA":
                for nama in ["Ruangan_0", "Ruangan_1", "Ruangan_4"]:
                    perintah_relay[f"{nama}_colokan"] = "OFF"
            elif status_teks == "KRITIS":
                for nama in ["Ruangan_0", "Ruangan_1", "Ruangan_4"]:
                    perintah_relay[f"{nama}_lampu"] = "OFF"
                    perintah_relay[f"{nama}_colokan"] = "OFF"
                perintah_relay["Ruangan_2_colokan"] = "OFF" # Ruang 2 Lampu tetap ON
                pesan_kritis = "🟠 KRITIS: Load shedding sebagian dieksekusi!"
            elif status_teks == "SANGAT KRITIS":
                for nama in ["Ruangan_0", "Ruangan_1", "Ruangan_2", "Ruangan_4"]:
                    perintah_relay[f"{nama}_lampu"] = "OFF"
                    perintah_relay[f"{nama}_colokan"] = "OFF"
                pesan_kritis = "🔴 SANGAT KRITIS: Semua OFF kecuali Ruangan 3!"

    elif pilihan_mode == "optimasi_malam":
        if 6 <= jam_sekarang <= 17:
            # 3. OPTIMASI MALAM (Waktu Siang: RUMAH KOSONG)
            pesan_mode = "Optimasi Malam (Waktu Siang - Rumah Kosong)"
            # Apapun status kuotanya, hajar mati semua kecuali Ruang 3!
            for nama in ["Ruangan_0", "Ruangan_1", "Ruangan_2", "Ruangan_4"]:
                perintah_relay[f"{nama}_lampu"] = "OFF"
                perintah_relay[f"{nama}_colokan"] = "OFF"
        else:
            # 4. OPTIMASI MALAM (Waktu Malam: Bebas tapi Dijatah)
            pesan_mode = "Optimasi Malam (Waktu Malam)"
            if status_teks == "AMAN":
                pass # Semua tetap ON
            elif status_teks == "WASPADA":
                for nama in ["Ruangan_0", "Ruangan_1", "Ruangan_4"]:
                    perintah_relay[f"{nama}_colokan"] = "OFF"
            elif status_teks == "KRITIS":
                for nama in ["Ruangan_0", "Ruangan_1", "Ruangan_4"]:
                    perintah_relay[f"{nama}_lampu"] = "OFF"
                    perintah_relay[f"{nama}_colokan"] = "OFF"
                perintah_relay["Ruangan_2_colokan"] = "OFF" # Ruang 2 Lampu tetap ON
                pesan_kritis = "🟠 KRITIS: Load shedding sebagian dieksekusi!"
            elif status_teks == "SANGAT KRITIS":
                for nama in ["Ruangan_0", "Ruangan_1", "Ruangan_2", "Ruangan_4"]:
                    perintah_relay[f"{nama}_lampu"] = "OFF"
                    perintah_relay[f"{nama}_colokan"] = "OFF"
                pesan_kritis = "🔴 SANGAT KRITIS: Semua OFF kecuali Ruangan 3!"

    elif pilihan_mode == "diemin_aja":
        pesan_mode = "Mode Manual Aktif."

    # --- F. GABUNGKAN PESAN TELEGRAM ---
    if status_diintervensi:
        pesan_telegram = f"⚠️ OVER BUDGET! Status diturunkan ke WASPADA.\nInfo Jadwal: {pesan_mode}"
    elif status_teks == "AMAN":
        pesan_telegram = f"✅ NORMAL: {pesan_mode}"
    else:
        pesan_telegram = f"{pesan_kritis}\nInfo Jadwal: {pesan_mode}"

    return angka_status, status_teks, perintah_relay, pesan_telegram