# imu_usb.py – le Pico lit la centrale (MPU6050) et envoie l'inclinaison au PC par l'USB, ~100 fois par seconde.
# À copier sur le Pico sous le nom main.py : il démarre tout seul dès que le Pico est branché.
# Au démarrage : 2 s de calibration du gyroscope, ROBOT IMMOBILE.
# Le PC envoie "C" au lancement de chaque programme : nouvelle calibration (réponse "C bx by bz g").
# Chaque ligne envoyée : "I roulis tangage vitesse_roulis vitesse_tangage" (degrés, °/s), axes de la carte.
import select
import sys
import time

from machine import Pin

import brochage as B
from mpu6050 import MPU6050, Inclinaison

led = Pin("LED", Pin.OUT)
i2c = B.i2c()
while B.MPU not in i2c.scan():          # centrale absente : la LED clignote vite, on réessaie
    led.toggle()
    print("E centrale absente (0x68) : VCC, GND, SDA GP4, SCL GP5, AD0 a GND ?")
    time.sleep_ms(300)
    i2c = B.i2c()

imu = MPU6050(i2c, B.MPU)
while imu.muette():                     # que des zéros : on la réveille encore (clone, alimentation instable…)
    led.toggle()
    print("E centrale muette (que des zeros) : puce 0x%02X, alimentation / condensateur du regulateur ?" % imu.qui)
    time.sleep_ms(500)
    imu = MPU6050(i2c, B.MPU)
led.on()
imu.calibrer_gyro(400)                  # ~1 s, robot immobile
filtre = Inclinaison(alpha=0.98)
led.off()

entree = select.poll()                  # le PC peut demander une recalibration : il envoie "C"
entree.register(sys.stdin, select.POLLIN)

n = 0
while True:
    if entree.poll(0):
        if sys.stdin.read(1) == "C":        # robot debout, immobile : nouveau biais du gyro, filtre remis à zéro
            led.on()
            biais, g = imu.calibrer_gyro(300)
            filtre = Inclinaison(alpha=0.98)
            print("C %.2f %.2f %.2f %.3f" % (biais[0], biais[1], biais[2], g))
            led.off()
    acc, gyro, _ = imu.lire()
    r, p = filtre.maj(acc, gyro)
    n += 1
    if n % 2 == 0:                      # mesures à ~200 Hz, envoi à ~100 Hz
        print("I %.2f %.2f %.1f %.1f" % (r, p, gyro[0], gyro[1]))
    if n % 100 == 0:
        led.toggle()                    # clignote lentement : tout va bien
    time.sleep_ms(4)
