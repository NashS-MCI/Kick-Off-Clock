from machine import Pin, I2C
from time import ticks_ms, ticks_diff

ADDR = 0x57
SAMPLE_RATE = 100      # Messwerte pro Sekunde
FINGER_MIN = 20000     # IR-Wert, ab dem ein Finger erkannt wird
FINGER_OFF = 16000     # erst unter diesem Wert gilt der Finger als weg (Hysterese gegen Flackern)
SLOPE_STEP = 5         # Abfall ueber 5 Samples (50 ms) messen
MIN_SLOPE = 40         # Mindest-Flankenhoehe gegen Rauschen
PEAK_DECAY = 0.998     # Flankenschwelle sinkt langsam (pro Sample) ...
SILENT_DECAY = 0.95    # ... und schnell, wenn laenger kein Schlag kam (z. B. nach Wackler)
MAX_IV_MS = 1500       # laengster gueltiger Abstand (min. 40 bpm)
STALE_MS = 2000        # kein Schlag seit 2 s: alten Wert nicht mehr ausgeben
CHECK_N = 4            # so viele Abstaende muessen zusammenpassen ...
CHECK_TOL = 0.2        # ... jeweils hoechstens 20 % vom Median entfernt

i2c = I2C(0, scl=Pin(22), sda=Pin(23), freq=400_000)

def reg_write(reg, val):
    i2c.writeto_mem(ADDR, reg, bytes([val]))

def reg_read(reg):
    return i2c.readfrom_mem(ADDR, reg, 1)[0]

def sensor_init():
    if reg_read(0xFF) != 0x15:
        raise RuntimeError("MAX30102 nicht gefunden (Verkabelung pruefen)")
    reg_write(0x09, 0x40)                       # Reset
    t0 = ticks_ms()
    while reg_read(0x09) & 0x40 and ticks_diff(ticks_ms(), t0) < 200:
        pass
    reg_write(0x08, 0x10)   # FIFO: kein Averaging, Rollover an
    reg_write(0x09, 0x03)   # Modus SpO2 (Rot + IR)
    reg_write(0x0A, 0x27)   # ADC 4096 nA, 100 sps, 411 us (18 Bit)
    reg_write(0x0C, 0x24)   # Rot-LED ca. 7 mA
    reg_write(0x0D, 0x24)   # IR-LED ca. 7 mA
    reg_write(0x04, 0)      # FIFO-Pointer leeren
    reg_write(0x05, 0)
    reg_write(0x06, 0)

def read_samples():
    n = (reg_read(0x04) - reg_read(0x06)) & 0x1F   # Anzahl neuer Samples
    if n == 0 and reg_read(0x05):                   # FIFO uebergelaufen (voll): alle 32 lesen
        n = 32
    if n == 0:
        return []
    data = i2c.readfrom_mem(ADDR, 0x07, 6 * n)     # je 3 Byte Rot + 3 Byte IR
    out = []
    for i in range(n):
        o = i * 6
        out.append(((data[o+3] << 16) | (data[o+4] << 8) | data[o+5]) & 0x3FFFF)
    return out

# --- Pulserkennung ---
# Bei jedem Herzschlag faellt das IR-Signal schnell ab (Blut stroemt ein) und steigt
# danach langsam wieder an. Erkannt wird deshalb die steile Abfallflanke.
# Langsame Aenderungen (Finger einschwingen, Atmung, Anpressdruck) stoeren dabei kaum.
finger = False
finger_since = 0
smooth = 0.0
hist = []
peak = MIN_SLOPE
armed = False
sample_nr = 0
last_beat = None
intervals = []

def median(vals):
    s = sorted(vals)
    return s[len(s) // 2]

def refractory_ms():
    # Sperrzeit nach einem Schlag: blendet die zweite kleine Welle (dikrote Welle,
    # ca. 300-400 ms nach dem Schlag) aus. Passt sich an den Puls an, max. 450 ms,
    # damit auch hohe Pulse (> 130 bpm) noch erkannt werden.
    if len(intervals) < 3:
        return 300
    return min(max(300, median(intervals) // 2), 450)

def process(ir):
    global finger, finger_since, smooth, hist, peak, armed, sample_nr, last_beat, intervals
    sample_nr += 1
    if ir < (FINGER_OFF if finger else FINGER_MIN):
        finger = False
        last_beat = None
        intervals = []
        return
    if not finger:                      # Finger frisch aufgelegt: neu starten
        finger = True
        finger_since = sample_nr
        smooth = ir
        hist = [ir] * SLOPE_STEP
        peak = MIN_SLOPE
        armed = False
    smooth += 0.4 * (ir - smooth)                   # Rauschen glaetten
    fall = hist.pop(0) - smooth                     # > 0, wenn das Signal faellt
    hist.append(smooth)
    t = sample_nr * 1000 // SAMPLE_RATE             # Zeit in ms aus dem Sample-Zaehler
    since = t - (finger_since * 1000 // SAMPLE_RATE if last_beat is None else last_beat)
    decay = SILENT_DECAY if since > MAX_IV_MS else PEAK_DECAY
    peak = max(peak * decay, min(fall, 2 * peak), MIN_SLOPE)   # typische Flankenhoehe
    if fall < 0.25 * peak:
        armed = True                                # Flanke vorbei, bereit fuer den naechsten Schlag
    elif fall > 0.6 * peak and armed and (last_beat is None or t - last_beat >= refractory_ms()):
        armed = False                               # ein Herzschlag erkannt
        if last_beat is not None and t - last_beat <= MAX_IV_MS:
            intervals.append(t - last_beat)
            if len(intervals) > 8:
                intervals.pop(0)
        last_beat = t                               # bei verpasstem Schlag nur hier neu ansetzen

def get_bpm():
    # Gibt nur einen Wert zurueck, wenn er glaubwuerdig ist, sonst None.
    if not finger or last_beat is None:
        return None
    if sample_nr * 1000 // SAMPLE_RATE - last_beat > STALE_MS:
        return None                                 # Schlaege bleiben aus: alter Wert ist ueberholt
    if len(intervals) < CHECK_N:
        return None
    recent = intervals[-CHECK_N:]
    med = median(recent)
    for iv in recent:
        if abs(iv - med) > CHECK_TOL * med:
            return None                             # Abstaende passen nicht zusammen (Wackler, Doppelzaehlung)
    return 60000 * CHECK_N / sum(recent)

# --- Hauptschleife ---
sensor_init()
print("Finger auf den Sensor legen. Zum Beenden: Stop in Thonny.")
t_read = ticks_ms()
t_print = ticks_ms()
try:
    while True:
        now = ticks_ms()
        if ticks_diff(now, t_read) >= 20:           # alle 20 ms den FIFO auslesen
            t_read = now
            for ir in read_samples():
                process(ir)
        if ticks_diff(now, t_print) >= 500:         # alle 500 ms ausgeben
            t_print = now
            if not finger:
                print("Kein Finger erkannt")
            else:
                b = get_bpm()
                print("Messe ..." if b is None else "Puls: {:.0f} bpm".format(b))
except KeyboardInterrupt:
    pass
finally:
    reg_write(0x09, 0x80)                           # Sensor abschalten (LEDs aus)
    print("Gestoppt")