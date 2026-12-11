// IMU test for an LSM6DSOX (accel + gyro) + LIS3MDL (magnetometer), e.g. the Adafruit 9-DoF board.
// Every 2 s: scans Wire1 (Qwiic) and Wire (SDA/SCL header), reads each chip's WHO_AM_I,
// and if they answer, configures them and reports accel (g), gyro (deg/s), mag (gauss), temp (C).
//   LSM6DSOX at 0x6A or 0x6B, WHO_AM_I (0x0F) must be 0x6C
//   LIS3MDL  at 0x1C or 0x1E, WHO_AM_I (0x0F) must be 0x3D
#include <Arduino_RouterBridge.h>
#include <Wire.h>

void report(String s) { Bridge.notify("report", s); }

String hex(int v) { String s = String(v, HEX); return (v < 16 ? "0x0" : "0x") + s; }

int readReg(TwoWire *b, uint8_t a, uint8_t r) {
    b->beginTransmission(a); b->write(r);
    if (b->endTransmission(false) != 0) return -1;
    if (b->requestFrom(a, (uint8_t)1) != 1) return -2;
    return b->read();
}
bool writeReg(TwoWire *b, uint8_t a, uint8_t r, uint8_t v) {
    b->beginTransmission(a); b->write(r); b->write(v);
    return b->endTransmission() == 0;
}
bool readN(TwoWire *b, uint8_t a, uint8_t r, uint8_t *buf, int n) {
    b->beginTransmission(a); b->write(r);
    if (b->endTransmission(false) != 0) return false;
    if (b->requestFrom(a, (uint8_t)n) != n) return false;
    for (int i = 0; i < n; i++) buf[i] = b->read();
    return true;
}
int16_t s16(uint8_t *p) { return (int16_t)(p[0] | (p[1] << 8)); }

void checkBus(TwoWire *b, const char *name) {
    String found;
    int n = 0;
    for (uint8_t a = 1; a < 127; a++) {
        b->beginTransmission(a);
        if (b->endTransmission() == 0) { found += (n++ ? " " : "") + hex(a); }
    }
    report(String(name) + " scan: " + (n ? found : "nothing answered"));
    for (uint8_t a : {0x6A, 0x6B}) {
        int id = readReg(b, a, 0x0F);
        if (id < 0) continue;
        report(String("  LSM6DSOX? at ") + hex(a) + " WHO_AM_I=" + hex(id) + (id == 0x6C ? " OK" : " (expected 0x6C)"));
        if (id != 0x6C) continue;
        writeReg(b, a, 0x12, 0x44);          // CTRL3_C: BDU + auto-increment
        writeReg(b, a, 0x10, 0x40);          // CTRL1_XL: 104 Hz, +-2 g
        writeReg(b, a, 0x11, 0x40);          // CTRL2_G: 104 Hz, 250 dps
        delay(50);
        uint8_t d[14];
        if (!readN(b, a, 0x20, d, 14)) { report("  LSM6DSOX: read failed"); continue; }
        float t = 25.0 + s16(d) / 256.0;
        float gx = s16(d + 2) * 0.00875, gy = s16(d + 4) * 0.00875, gz = s16(d + 6) * 0.00875;
        float ax = s16(d + 8) * 0.000061, ay = s16(d + 10) * 0.000061, az = s16(d + 12) * 0.000061;
        float mag = sqrt(ax * ax + ay * ay + az * az);
        report("  accel g: " + String(ax, 3) + " " + String(ay, 3) + " " + String(az, 3) + "  |a|=" + String(mag, 3) +
               "  gyro dps: " + String(gx, 2) + " " + String(gy, 2) + " " + String(gz, 2) + "  temp C: " + String(t, 1));
    }
    for (uint8_t a : {0x1C, 0x1E}) {
        int id = readReg(b, a, 0x0F);
        if (id < 0) continue;
        report(String("  LIS3MDL? at ") + hex(a) + " WHO_AM_I=" + hex(id) + (id == 0x3D ? " OK" : " (expected 0x3D)"));
        if (id != 0x3D) continue;
        writeReg(b, a, 0x20, 0x70);          // CTRL_REG1: ultra-high-perf XY, 10 Hz
        writeReg(b, a, 0x21, 0x00);          // CTRL_REG2: +-4 gauss
        writeReg(b, a, 0x23, 0x0C);          // CTRL_REG4: ultra-high-perf Z
        writeReg(b, a, 0x22, 0x00);          // CTRL_REG3: continuous
        delay(150);
        uint8_t d[6];
        if (!readN(b, a, 0x28 | 0x80, d, 6)) { report("  LIS3MDL: read failed"); continue; }
        float mx = s16(d) / 6842.0, my = s16(d + 2) / 6842.0, mz = s16(d + 4) / 6842.0;
        report("  mag gauss: " + String(mx, 3) + " " + String(my, 3) + " " + String(mz, 3) +
               "  |m|=" + String(sqrt(mx * mx + my * my + mz * mz), 3));
    }
}

String levels() {
    // idle I2C lines must read HIGH (pull-ups); LOW means shorted, a chip holding the bus, or no pull-ups
    pinMode(SDA, INPUT); pinMode(SCL, INPUT);
    delay(5);
    return String("header SDA=") + (digitalRead(SDA) ? "HIGH" : "LOW") + " SCL=" + (digitalRead(SCL) ? "HIGH" : "LOW");
}

String lineLevels;

void setup() {
    Bridge.begin();
    lineLevels = levels();
    Wire.begin(); Wire.setClock(100000);
    Wire1.begin(); Wire1.setClock(100000);
}

unsigned long last = 0;
void loop() {
    if (millis() - last < 2000) return;
    last = millis();
    report("---- alive " + String(millis() / 1000) + " s; at boot: " + lineLevels);
    report("scanning Wire1 (Qwiic)...");
    checkBus(&Wire1, "Wire1 (Qwiic)");
    report("scanning Wire (SDA/SCL pins)...");
    checkBus(&Wire, "Wire (SDA/SCL pins)");
}
