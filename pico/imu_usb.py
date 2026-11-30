# imu_usb.py – le Pico lit la centrale (MPU6050) et envoie l'inclinaison au PC par l'USB, ~100 fois par seconde.
# À copier sur le Pico sous le nom main.py : il démarre tout seul dès que le Pico est branché.
# Au démarrage : 2 s de calibration du gyroscope, ROBOT IMMOBILE.
# Chaque ligne envoyée : "I roulis tangage vitesse_roulis vitesse_tangage" (degrés, °/s), axes de la carte.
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

n = 0
while True:
    acc, gyro, _ = imu.lire()
    r, p = filtre.maj(acc, gyro)
    n += 1
    if n % 2 == 0:                      # mesures à ~200 Hz, envoi à ~100 Hz
        print("I %.2f %.2f %.1f %.1f" % (r, p, gyro[0], gyro[1]))
    if n % 100 == 0:
        led.toggle()                    # clignote lentement : tout va bien
    time.sleep_ms(4)
