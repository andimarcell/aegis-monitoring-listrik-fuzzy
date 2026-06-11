import numpy as np
import skfuzzy as fuzz
from skfuzzy import control as ctrl

# ==========================================
# 1. INITIALIZATION (Resolusi Tinggi 0.1)
# ==========================================
kuota = ctrl.Antecedent(np.arange(0, 101, 0.1), 'sisa_kuota')
waktu = ctrl.Antecedent(np.arange(0, 24.1, 0.1), 'waktu')
status = ctrl.Consequent(np.arange(0, 101, 0.1), 'status_sistem')

# ==========================================
# 2. MEMBERSHIP FUNCTIONS (REVISI DOSEN)
# ==========================================
kuota['sangat_menipis'] = fuzz.trapmf(kuota.universe, [0, 0, 10, 20])
kuota['menipis']        = fuzz.trimf(kuota.universe,  [10, 25, 40])
kuota['cukup']          = fuzz.trimf(kuota.universe,  [30, 50, 70])
kuota['banyak']         = fuzz.trimf(kuota.universe,  [60, 75, 90])
kuota['sangat_banyak']  = fuzz.trapmf(kuota.universe, [80, 90, 100, 100])

waktu['dini_hari'] = fuzz.trapmf(waktu.universe, [0, 0, 4, 6])
waktu['pagi']      = fuzz.trimf(waktu.universe,  [4, 7, 10])
waktu['siang']     = fuzz.trapmf(waktu.universe, [9, 11, 15, 18])  # Diperlebar ke 18.00 (Mulus)
waktu['malam']     = fuzz.trapmf(waktu.universe, [16, 18, 24, 24])

# Penyesuaian batas centroid agar selaras dengan hardware (<30% = WASPADA/KRITIS)
status['sangat_kritis'] = fuzz.trapmf(status.universe, [0, 0, 5, 10])
status['kritis']        = fuzz.trimf(status.universe,  [5, 10, 20])
status['waspada']       = fuzz.trimf(status.universe,  [15, 25, 35])
status['aman']          = fuzz.trimf(status.universe,  [30, 50, 70])
status['sangat_aman']   = fuzz.trapmf(status.universe, [60, 80, 100, 100])

# ==========================================
# 3. RULE BASE (REVISI DOSEN - OPTIMIS)
# ==========================================
rules = [
    ctrl.Rule(kuota['sangat_banyak'] & waktu['pagi'], status['sangat_aman']),
    ctrl.Rule(kuota['sangat_banyak'] & waktu['siang'], status['sangat_aman']),
    ctrl.Rule(kuota['sangat_banyak'] & waktu['malam'], status['sangat_aman']), 
    ctrl.Rule(kuota['sangat_banyak'] & waktu['dini_hari'], status['sangat_aman']),
    
    ctrl.Rule(kuota['banyak'] & waktu['pagi'], status['sangat_aman']), 
    ctrl.Rule(kuota['banyak'] & waktu['siang'], status['sangat_aman']),
    ctrl.Rule(kuota['banyak'] & waktu['malam'], status['aman']), 
    ctrl.Rule(kuota['banyak'] & waktu['dini_hari'], status['aman']),
    
    ctrl.Rule(kuota['cukup'] & waktu['pagi'], status['aman']), 
    ctrl.Rule(kuota['cukup'] & waktu['siang'], status['aman']),
    ctrl.Rule(kuota['cukup'] & waktu['malam'], status['waspada']), 
    ctrl.Rule(kuota['cukup'] & waktu['dini_hari'], status['aman']), 
    
    ctrl.Rule(kuota['menipis'] & waktu['pagi'], status['waspada']), 
    ctrl.Rule(kuota['menipis'] & waktu['siang'], status['waspada']),
    ctrl.Rule(kuota['menipis'] & waktu['malam'], status['kritis']), 
    ctrl.Rule(kuota['menipis'] & waktu['dini_hari'], status['waspada']), 
    
    ctrl.Rule(kuota['sangat_menipis'] & waktu['pagi'], status['kritis']), 
    ctrl.Rule(kuota['sangat_menipis'] & waktu['siang'], status['kritis']),
    ctrl.Rule(kuota['sangat_menipis'] & waktu['malam'], status['sangat_kritis']),
    ctrl.Rule(kuota['sangat_menipis'] & waktu['dini_hari'], status['sangat_kritis'])
]

# ==========================================
# 4. ENGINE
# ==========================================
sistem_kontrol = ctrl.ControlSystem(rules)
fuzzy_engine = ctrl.ControlSystemSimulation(sistem_kontrol)

def hitung_status_fuzzy(input_kuota, input_jam):
    fuzzy_engine.input['sisa_kuota'] = input_kuota
    fuzzy_engine.input['waktu'] = input_jam
    fuzzy_engine.compute()
    return fuzzy_engine.output['status_sistem']