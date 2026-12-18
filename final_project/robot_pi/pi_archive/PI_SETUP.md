# Setting up a Raspberry Pi for rocky

How the original Pi was configured (Raspberry Pi 4 Model B, Raspberry Pi OS based on
Debian 13 "trixie", Python 3.13). Follow this on a new board.

## 1. System settings

In `/boot/firmware/config.txt` (then reboot):

```
dtparam=i2c_arm=on            # I2C, for the IMU
dtoverlay=pwm,pin=18,func=2   # hardware PWM on GPIO18 (pin 12), for the claw servo
```

Add `i2c-dev` to `/etc/modules`. The user needs the `dialout` (servo bus USB serial),
`gpio`, and `i2c` groups: `sudo usermod -aG dialout,gpio,i2c $USER`, then log in again.

## 2. Wiring

- **Leg servos:** the 10 LX-16A bus servos daisy-chain to the BusLinker board, which
  plugs into the Pi by USB. It shows up as
  `/dev/serial/by-id/usb-1a86_USB_Serial-if00-port0` (set in `config/robot.yaml`).
  Servo supply 7.4 V. Power the servos before plugging in the USB.
- **Claw:** hobby servo signal on GPIO18 = physical pin 12, ground to a Pi GND pin
  (pin 14), its own supply.
- **IMU:** I2C bus 1.

## 3. Code

```bash
git clone --branch final-project https://github.com/JulianGM9/ME193-AIRobotics.git
cd ME193-AIRobotics/final_project/robot_pi
python3 -m venv --system-site-packages .venv   # system packages for lgpio / gpiozero
.venv/bin/pip install -r requirements.txt
.venv/bin/python -m unittest discover -s tests # offline, nothing moves
```

The servo calibration is in `config/servos.yaml`. It belongs to these particular
servos, so if a servo is replaced or re-horned, recalibrate it with `tools.calibrate`.

## 4. The shared key (for the MQTT skill server only)

The skill server checks every command from the UNO Q with a shared HMAC key, kept at
`~/.config/rocky/skill_hmac.key` (mode 600). **It is never in git.** Copy it from the
UNO Q by hand, or make a new one and put it on both devices. The driving app and the
keyboard tools don't need it.

## 5. Run

See `../README.md`: `.venv/bin/python -m webapp` for the phone / computer driving app.
