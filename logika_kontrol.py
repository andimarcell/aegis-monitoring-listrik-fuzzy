from fuzzy_engine import hitung_status_fuzzy as hitung_fuzzy

def tentukan_aksi(kuota_sekarang, jam_sekarang, pilihan_mode="optimasi_malam"):
    angka_status = hitung_fuzzy(kuota_sekarang, jam_sekarang)
    
    # 1. INISIALISASI 5 RUANGAN DENGAN NAMA BARU (Default ON Semua)
    daftar_ruangan = ["Kamar_Yu_Gita", "Kamar_Linggar", "Kamar_Yu_Anes", "Ruang_MesinCuci", "Tempat_Jemuran"]
    
    perintah_relay = {}
    for nama in daftar_ruangan:
        perintah_relay[f"{nama}_lampu"] = "ON"
        perintah_relay[f"{nama}_colokan"] = "ON"
        
    pesan_telegram = ""
    status_teks = "AMAN"

    # ==========================================
    # LOGIKA EKSEKUSI BERDASARKAN TINGKAT BAHAYA & PERSENTASE BEBAN
    # ==========================================
    if angka_status > 65:
        pesan_telegram = "✅ NORMAL: Pemakaian listrik aman. Semua ruangan menyala penuh."
    
    else:
        status_teks = "WASPADA" if angka_status > 50 else ("KRITIS" if angka_status > 30 else "SANGAT KRITIS")
        
        # --- MODE 1: MATIIN PAKSA / MODE DARURAT ---
        if pilihan_mode in ["matiin_paksa", "mode_darurat"]:
            if status_teks == "WASPADA":
                # Kurbankan prioritas terendah (15%): Gita, Linggar, Jemuran
                for nama in ["Kamar_Yu_Gita", "Kamar_Linggar", "Tempat_Jemuran"]:
                    perintah_relay[f"{nama}_colokan"] = "OFF"
                pesan_telegram = "🟡 WASPADA: Mematikan colokan prioritas rendah (15%) untuk menghemat."
            
            elif status_teks == "KRITIS":
                # Kurbankan 15% + 20% (Kamar Anes yang ada setrika)
                for nama in ["Kamar_Yu_Gita", "Kamar_Linggar", "Tempat_Jemuran", "Kamar_Yu_Anes"]:
                    perintah_relay[f"{nama}_colokan"] = "OFF"
                pesan_telegram = "🟠 KRITIS: Mematikan colokan s/d prioritas medium (20%)."
            
            elif status_teks == "SANGAT KRITIS":
                # Padamkan SEMUA kecuali Mesin Cuci (35%)
                for nama in ["Kamar_Yu_Gita", "Kamar_Linggar", "Tempat_Jemuran", "Kamar_Yu_Anes"]:
                    perintah_relay[f"{nama}_colokan"] = "OFF"
                    perintah_relay[f"{nama}_lampu"] = "OFF" # Ekstrem: Lampu juga dimatikan
                pesan_telegram = "🔴 SANGAT KRITIS: Semua dipadamkan, kecuali Mesin Cuci (35%) tetap ON!"

        # --- MODE 2: OPTIMASI MALAM ---
        elif pilihan_mode == "optimasi_malam":
            if 6 <= jam_sekarang <= 17: 
                # SIANG HARI: Matikan SEMUA LAMPU, colokan bebas nyala
                for nama in daftar_ruangan: 
                    perintah_relay[f"{nama}_lampu"] = "OFF"
                pesan_telegram = f"☀️ OPTIMASI MALAM ({status_teks}): Siang hari, mematikan Lampu agar kuota malam aman."
            else:
                # MALAM HARI: Lampu wajib nyala, kurbankan colokan non-prioritas (15%)
                for nama in ["Kamar_Yu_Gita", "Kamar_Linggar", "Tempat_Jemuran"]: 
                    perintah_relay[f"{nama}_colokan"] = "OFF"
                pesan_telegram = f"🌙 OPTIMASI MALAM ({status_teks}): Malam tiba! Lampu ON, mematikan colokan prioritas rendah."

        # --- MODE 3: OPTIMASI SIANG ---
        elif pilihan_mode == "optimasi_siang":
            if 6 <= jam_sekarang <= 17:
                # SIANG HARI: Matikan Lampu, matikan colokan jemuran
                for nama in daftar_ruangan: 
                    perintah_relay[f"{nama}_lampu"] = "OFF"
                perintah_relay["Tempat_Jemuran_colokan"] = "OFF" 
                pesan_telegram = f"☀️ OPTIMASI SIANG ({status_teks}): Lampu mati, fokus daya colokan kamar & mesin cuci."
            else:
                # MALAM HARI: Potong ekstrem demi besok siang (Matikan selain Mesin Cuci)
                for nama in ["Kamar_Yu_Gita", "Kamar_Linggar", "Tempat_Jemuran", "Kamar_Yu_Anes"]: 
                    perintah_relay[f"{nama}_lampu"] = "OFF"
                    perintah_relay[f"{nama}_colokan"] = "OFF"
                pesan_telegram = f"🌙 OPTIMASI SIANG ({status_teks}): Menghemat ekstrem malam ini agar besok pagi kuota aman!"

        # --- MODE 4: DIEMIN AJA ---
        elif pilihan_mode == "diemin_aja":
            pesan_telegram = f"⚠️ WARNING ({status_teks}): Penggunaan kritis!\nPilih tindakan di bot Telegram!"

    return angka_status, status_teks, perintah_relay, pesan_telegram