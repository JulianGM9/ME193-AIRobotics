// Finger-code lock - MCU side (Phase 6, DECISIONS.md D33).
//
// The microcontroller does no thinking: Linux runs the camera, the network and the state machine
// (handlock/lockfsm.py), and this sketch is its hands.
//   Linux -> MCU  show(bits)   104 chars of '0'/'1', the 13x8 LED-matrix frame row by row (handlock/matrix.py)
//   Linux -> MCU  servo(deg)   MG995 angle (configs/lock.yaml: servo.locked_deg / open_deg)
//   MCU -> Linux  button(n)    the push button was pressed (n = press count)
//
// Wiring: button between D2 and GND (internal pull-up, so pressed = LOW).
//         MG995 signal (orange) to D9. Power the servo from its own 5-6 V supply, NOT the board's 5 V pin:
//         it draws up to ~1.5 A when it starts or stalls. Connect that supply's GND to the board's GND.

#include "Arduino_RouterBridge.h"
#include <Arduino_LED_Matrix.h>
#include <Servo.h>

const int BUTTON_PIN = 2;
const int SERVO_PIN = 9;
const int LOCKED_DEG = 0;  // where the servo goes at power-up, before Linux says anything
const unsigned long DEBOUNCE_MS = 30;

const int MATRIX_COLS = 13;
const int MATRIX_ROWS = 8;

Arduino_LED_Matrix matrix;
Servo servo;
uint8_t frame[MATRIX_COLS * MATRIX_ROWS];

int button_stable = HIGH, button_last = HIGH;
unsigned long button_changed_ms = 0;
int presses = 0;

void show(String bits) {
    if (bits.length() != MATRIX_COLS * MATRIX_ROWS) return;
    for (int i = 0; i < MATRIX_COLS * MATRIX_ROWS; i++) frame[i] = bits[i] == '1';
    matrix.draw(frame);
}

void set_servo(int deg) {
    servo.write(constrain(deg, 0, 180));
}

void setup() {
    Bridge.begin();
    Monitor.begin();
    matrix.begin();
    matrix.setGrayscaleBits(1);  // plain on/off
    pinMode(BUTTON_PIN, INPUT_PULLUP);
    servo.attach(SERVO_PIN);
    servo.write(LOCKED_DEG);
    // provide_safe: the handler runs in the main loop, never in the middle of the button check
    Bridge.provide_safe("show", show);
    Bridge.provide_safe("servo", set_servo);

    // Until Linux has started (camera + model take a while), show a dot in each corner: "MCU alive"
    for (int i = 0; i < MATRIX_COLS * MATRIX_ROWS; i++) frame[i] = 0;
    frame[0] = frame[MATRIX_COLS - 1] = frame[(MATRIX_ROWS - 1) * MATRIX_COLS] = frame[MATRIX_ROWS * MATRIX_COLS - 1] = 1;
    matrix.draw(frame);
}

void loop() {
    // Debounce: a mechanical button bounces for a few ms, so a change only counts once it has held DEBOUNCE_MS
    int reading = digitalRead(BUTTON_PIN);
    if (reading != button_last) {
        button_last = reading;
        button_changed_ms = millis();
    }
    if (reading != button_stable && millis() - button_changed_ms >= DEBOUNCE_MS) {
        button_stable = reading;
        if (button_stable == LOW) {
            presses++;
            Monitor.println("button");
            Bridge.notify("button", presses);
        }
    }
}
