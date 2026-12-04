from machine import Pin, I2C
from time import ticks_ms, ticks_diff

ADDR = 0x57
SAMPLE_RATE = 100      # Messwerte pro Sekunde
FINGER_MIN = 20000     # IR-Wert, ab dem ein Finger erkannt wird
MIN_AMP = 300          # Mindest-Signalstärke gegen Rauschen

i2c = I2C(0, scl=Pin(22), sda=Pin(21), freq=400_000)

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
    if n == 0:
        return []
    data = i2c.readfrom_mem(ADDR, 0x07, 6 * n)     # je 3 Byte Rot + 3 Byte IR
    out = []
    for i in range(n):
        o = i * 6
        out.append(((data[o+3] << 16) | (data[o+4] << 8) | data[o+5]) & 0x3FFFF)
    return out

# --- Pulserkennung ---
finger = False
dc = 0.0
filt = 0.0
amp = 0.0
armed = False
sample_nr = 0
last_beat = None
intervals = []

def process(ir):
    global finger, dc, filt, amp, armed, sample_nr, last_beat, intervals
    sample_nr += 1
    if ir < FINGER_MIN:
        finger = False
        last_beat = None
        intervals = []
        return
    if not finger:                      # Finger frisch aufgelegt: Filter neu starten
        finger = True
        dc = ir
        filt = 0.0
        amp = 0.0
        armed = False
    dc += 0.01 * (ir - dc)                          # langsamer Mittelwert (Gleichanteil)
    filt += 0.2 * ((ir - dc) - filt)                # geglaettetes Pulssignal
    amp = max(amp * 0.995, abs(filt), MIN_AMP)      # Signalstaerke mit Abklingen
    thr = amp * 0.3
    if filt > thr:
        armed = True
    elif filt < -thr and armed:                     # ein Herzschlag erkannt
        armed = False
        t = sample_nr * 1000 // SAMPLE_RATE         # Zeit in ms aus dem Sample-Zaehler
        if last_beat is None:
            last_beat = t
        else:
            iv = t - last_beat
            if 300 <= iv <= 1500:                   # 40 bis 200 bpm
                intervals.append(iv)
                if len(intervals) > 5:
                    intervals.pop(0)
                last_beat = t
            elif iv > 1500:                         # Schlag verpasst: neu starten
                intervals = []
                last_beat = t

def get_bpm():
    if len(intervals) < 3:
        return None
    mid = sorted(intervals)[len(intervals) // 2]    # Median der letzten Intervalle
    return 60000 / mid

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