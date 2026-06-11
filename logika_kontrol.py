from fuzzy_engine import hitung_status_fuzzy as hitung_fuzzy

def tentukan_aksi(sisa_kwh_aktif, jam_sekarang, pilihan_mode="optimasi_malam", pemakaian_hari_ini=0.0):
    # Mengonversi kWh aktif kembali menjadi persentase kuota (0-100%)
    KAPASITAS_METERAN_MAKS = 100.0
    kuota_sekarang = min(100.0, (sisa_kwh_aktif / KAPASITAS_METERAN_MAKS) * 100.0)
    
    angka_status = hitung_fuzzy(kuota_sekarang, jam_sekarang)
    
    # 1. INISIALISASI 5 RUANGAN DENGAN NAMA BARU
    daftar_ruangan = ["Kamar_Yu_Gita", "Kamar_Linggar", "Kamar_Yu_Anes", "Ruang_MesinCuci", "Tempat_Jemuran"]
    
    # --- A. EKSEKUSI MUTLAK: PADAMKAN SEMUA ---
    if pilihan_mode == "matiin_paksa":
        perintah_relay = {}
        for nama in daftar_ruangan:
            perintah_relay[f"{nama}_lampu"] = "OFF"
            perintah_relay[f"{nama}_colokan"] = "OFF"
        pesan_telegram = "🌑 MATI TOTAL: Semua saklar dimatikan secara paksa oleh sistem."
        return angka_status, "MATI TOTAL", perintah_relay, pesan_telegram
        
    # --- B. EKSEKUSI MUTLAK: NYALAKAN SEMUA ---
    if pilihan_mode == "open_loop":
        perintah_relay = {}
        for nama in daftar_ruangan:
            perintah_relay[f"{nama}_lampu"] = "ON"
            perintah_relay[f"{nama}_colokan"] = "ON"
        pesan_telegram = "⚡ OPEN LOOP: Semua saklar dinyalakan secara paksa oleh sistem."
        return angka_status, "OPEN LOOP", perintah_relay, pesan_telegram
    
    # --- C. INISIALISASI DEFAULT UNTUK MODE OTOMATIS AI ---
    perintah_relay = {}
    for nama in daftar_ruangan:
        perintah_relay[f"{nama}_lampu"] = "ON"
        perintah_relay[f"{nama}_colokan"] = "ON"
        
    pesan_telegram = ""
    
    # Konversi angka output fuzzy ke label teks (Centroid baru di bawah 30% adalah kritis)
    if angka_status >= 50.0:
        status_teks = "AMAN"
    elif 25.0 <= angka_status < 50.0:
        status_teks = "WASPADA"
    elif 10.0 <= angka_status < 25.0:
        status_teks = "KRITIS"
    else:
        status_teks = "SANGAT KRITIS"

    # =========================================================================
    # 2. LOGIKA REVISI DOSEN: MODEL 10 HARI (ADAPTIVE DAILY BUDGETING)
    # =========================================================================
    SISA_HARI_SIKLUS = 10.0
    # Jatah harian dinamis = Sisa kWh aktif / 10 hari
    jatah_harian_kwh = max(0.5, sisa_kwh_aktif / SISA_HARI_SIKLUS) 

    # Cek apakah pemakaian hari ini sudah melewati jatah harian
    apakah_over_budget = pemakaian_hari_ini > jatah_harian_kwh

    # Intervensi Status: Jika over budget, turunkan paksa status AMAN menjadi WASPADA
    status_diintervensi = False
    if status_teks == "AMAN" and apakah_over_budget:
        status_teks = "WASPADA"
        status_diintervensi = True
        pesan_telegram = f"⚠️ <b>OVER BUDGET!</b> ⚠️\nPemakaian hari ini (<b>{round(pemakaian_hari_ini, 3)} kWh</b>) melebihi jatah harian (<b>{round(jatah_harian_kwh, 3)} kWh</b>). AI menurunkan paksa status ke <b>WASPADA</b> demi hemat kuota!"

    # =========================================================================
    # 3. LOGIKA EKSEKUSI RELAY BERDASARKAN STATUS AKHIR
    # =========================================================================
    if status_teks == "AMAN":
        pesan_telegram = "✅ NORMAL: Pemakaian listrik aman. Semua ruangan menyala penuh."
    
    else:
        # --- MODE 1: MATIIN PAKSA / MODE DARURAT ---
        if pilihan_mode in ["matiin_paksa", "mode_darurat"]:
            if status_teks == "WASPADA":
                # Gita, Linggar, Jemuran colokan mati
                for nama in ["Kamar_Yu_Gita", "Kamar_Linggar", "Tempat_Jemuran"]:
                    perintah_relay[f"{nama}_colokan"] = "OFF"
                if not status_diintervensi:
                    pesan_telegram = "🟡 WASPADA: Mematikan colokan prioritas rendah (15%) untuk menghemat."
            
            elif status_teks == "KRITIS":
                for nama in ["Kamar_Yu_Gita", "Kamar_Linggar", "Tempat_Jemuran", "Kamar_Yu_Anes"]:
                    perintah_relay[f"{nama}_colokan"] = "OFF"
                pesan_telegram = "🟠 KRITIS: Mematikan colokan s/d prioritas medium (20%)."
            
            elif status_teks == "SANGAT KRITIS":
                for nama in ["Kamar_Yu_Gita", "Kamar_Linggar", "Tempat_Jemuran", "Kamar_Yu_Anes"]:
                    perintah_relay[f"{nama}_colokan"] = "OFF"
                    perintah_relay[f"{nama}_lampu"] = "OFF"
                pesan_telegram = "🔴 SANGAT KRITIS: Semua dipadamkan, kecuali Mesin Cuci (35%) tetap ON!"

        # --- MODE 2: OPTIMASI MALAM (Fokus Pertahankan Relay Lampu Kamar tetap ON) ---
        elif pilihan_mode == "optimasi_malam":
            if 6 <= jam_sekarang <= 17: 
                # Siang: Lampu OFF semua, colokan bebas
                for nama in daftar_ruangan: 
                    perintah_relay[f"{nama}_lampu"] = "OFF"
                if not status_diintervensi:
                    pesan_telegram = f"☀️ OPTIMASI MALAM ({status_teks}): Siang hari, mematikan Lampu agar kuota malam aman."
            else:
                # Malam: Lampu wajib ON semua, matikan colokan prioritas rendah
                for nama in ["Kamar_Yu_Gita", "Kamar_Linggar", "Tempat_Jemuran"]: 
                    perintah_relay[f"{nama}_colokan"] = "OFF"
                if not status_diintervensi:
                    pesan_telegram = f"🌙 OPTIMASI MALAM ({status_teks}): Malam tiba! Lampu ON, mematikan colokan prioritas rendah."

        # --- MODE 3: OPTIMASI SIANG (Heavy Load/Mesin Cuci dimatikan duluan) ---
        elif pilihan_mode == "optimasi_siang":
            if 6 <= jam_sekarang <= 17:
                # Siang: Matikan Lampu, matikan colokan Mesin Cuci (Heavy load)
                for nama in daftar_ruangan: 
                    perintah_relay[f"{nama}_lampu"] = "OFF"
                perintah_relay["Ruang_MesinCuci_colokan"] = "OFF" 
                if not status_diintervensi:
                    pesan_telegram = f"☀️ OPTIMASI SIANG ({status_teks}): Mematikan beban berat mesin cuci demi daya siang."
            else:
                # Malam: Hemat ekstrem, matikan colokan dan lampu selain Mesin Cuci
                for nama in ["Kamar_Yu_Gita", "Kamar_Linggar", "Tempat_Jemuran", "Kamar_Yu_Anes"]: 
                    perintah_relay[f"{nama}_lampu"] = "OFF"
                    perintah_relay[f"{nama}_colokan"] = "OFF"
                if not status_diintervensi:
                    pesan_telegram = f"🌙 OPTIMASI SIANG ({status_teks}): Menghemat ekstrem malam ini agar besok pagi kuota aman!"

        # --- MODE 4: DIEMIN AJA ---
        elif pilihan_mode == "diemin_aja":
            if not status_diintervensi:
                pesan_telegram = f"⚠️ WARNING ({status_teks}): Penggunaan kritis! Pilih tindakan di bot Telegram!"

    return angka_status, status_teks, perintah_relay, pesan_telegram