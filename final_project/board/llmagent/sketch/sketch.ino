// llmagent: MCU side. Linux calls these over the Bridge (all handlers run in loop(), never
// in an interrupt, and nothing here blocks, so estop is handled within one loop pass):
//
//   matrix_text(text, speed_ms) -> ms for one scroll pass (0 if the text fits without scrolling)
//   matrix_flash(text, times, interval_ms) -> ms until the blinking ends; the text stays shown after
//   countdown(seconds, end_text) -> total ms; shows seconds left (1 s ticks), then flashes end_text
//   matrix_clear()              -> 1
//   estop()                     -> 1   motors off, servos neutral (Stage 4), matrix cleared
//   ping()                      -> millis(), for measuring Bridge round trips
//
// Text uses a 5x7 font (font5x7.h). 13 columns fit 2 characters; longer text scrolls
// right-to-left continuously, one column every speed_ms, until replaced or cleared.

#include <Arduino_RouterBridge.h>
#include <Arduino_LED_Matrix.h>
#include "font5x7.h"

const int COLS = 13, ROWS = 8;
const int MAX_CHARS = 64;
const int SPEED_MIN = 40, SPEED_MAX = 300;

Arduino_LED_Matrix matrix;
uint8_t strip[MAX_CHARS * FONT_W];   // one byte per text column, bit r = row r
int stripLen = 0;                    // columns in use
int offset = 0;                      // strip column shown in matrix column 0 (negative = blank lead-in)
bool scrolling = false;
unsigned long stepMs = 90, lastStep = 0;
const int FLASH_TIMES_MAX = 10, FLASH_MS_MIN = 150, FLASH_MS_MAX = 1000;
int flashToggles = 0;               // on/off changes still to do (2 per blink)
bool flashVisible = true;
unsigned long flashMs = 400, lastFlash = 0;
const int COUNTDOWN_MAX = 60, END_FLASHES = 3, END_FLASH_MS = 300;
int countdownLeft = 0;              // seconds still to show; 0 = no countdown running
unsigned long countdownNext = 0;    // millis() of the next tick
String countdownEnd;

void render() {
    uint8_t frame[COLS * ROWS] = {0};
    for (int x = 0; flashVisible && x < COLS; x++) {
        int c = offset + x;
        if (c < 0 || c >= stripLen) continue;
        for (int r = 0; r < ROWS; r++) frame[r * COLS + x] = (strip[c] >> r) & 1;
    }
    matrix.draw(frame);
}

// Draws text (static if it fits, else scrolling). Internal: doesn't cancel anything.
int showText(String text, int speed) {
    int n = min((int)text.length(), MAX_CHARS);
    stripLen = 0;
    for (int i = 0; i < n; i++) {
        int ch = (unsigned char)text[i];
        if (ch < FONT_FIRST || ch > FONT_LAST) ch = '?';
        const uint8_t *g = FONT[ch - FONT_FIRST];
        for (int x = 0; x < FONT_W; x++) {
            uint8_t col = 0;
            for (int r = 0; r < FONT_H; r++)
                if (g[r] & (0x80 >> x)) col |= 1 << r;
            strip[stripLen++] = col;
        }
    }
    int visible = stripLen > 0 ? stripLen - 1 : 0;   // each glyph ends in a blank spacing column
    stepMs = constrain(speed, SPEED_MIN, SPEED_MAX);
    if (visible <= COLS) {                            // fits: centre it, no scrolling
        scrolling = false;
        offset = -(COLS - visible) / 2;
        render();
        return 0;
    }
    scrolling = true;                                 // enter from the right edge
    offset = -COLS;
    lastStep = millis();
    render();
    return (int)((stripLen + COLS) * stepMs);         // one full pass, in ms
}

void startFlash(String text, int times, int interval) {
    flashToggles = 0;
    flashVisible = true;
    showText(text, 90);
    flashMs = constrain(interval, FLASH_MS_MIN, FLASH_MS_MAX);
    flashToggles = 2 * constrain(times, 1, FLASH_TIMES_MAX);
    flashVisible = true;
    lastFlash = millis();
}

// Anything new from Linux replaces whatever was running.
void cancelEffects() {
    countdownLeft = 0;
    flashToggles = 0;
    flashVisible = true;
}

int matrix_text(String text, int speed) {
    cancelEffects();
    return showText(text, speed);
}

int matrix_flash(String text, int times, int interval) {
    cancelEffects();
    startFlash(text, times, interval);
    return (int)(flashToggles * flashMs);
}

int countdown(int seconds, String endText) {
    cancelEffects();
    countdownLeft = constrain(seconds, 1, COUNTDOWN_MAX);
    countdownEnd = endText.length() ? endText : String("GO");
    countdownNext = millis() + 1000;
    showText(String(countdownLeft), 90);
    return countdownLeft * 1000 + 2 * END_FLASHES * END_FLASH_MS;
}

int matrix_clear() {
    cancelEffects();
    scrolling = false;
    stripLen = 0;
    render();
    return 1;
}

int estop() {
    // Stage 4: motors off and servos neutral go here first.
    return matrix_clear();
}

int ping() {
    return (int)millis();
}

void setup() {
    matrix.begin();
    matrix.setGrayscaleBits(1);
    matrix_clear();                    // safe state on every boot/reset
    Bridge.begin();
    Bridge.provide_safe("matrix_text", matrix_text);
    Bridge.provide_safe("matrix_flash", matrix_flash);
    Bridge.provide_safe("countdown", countdown);
    Bridge.provide_safe("matrix_clear", matrix_clear);
    Bridge.provide_safe("estop", estop);
    Bridge.provide_safe("ping", ping);
}

void loop() {
    if (countdownLeft > 0 && (long)(millis() - countdownNext) >= 0) {
        countdownNext += 1000;                         // exact 1 s ticks, no drift
        if (--countdownLeft > 0) showText(String(countdownLeft), 90);
        else startFlash(countdownEnd, END_FLASHES, END_FLASH_MS);
    }
    if (flashToggles > 0 && millis() - lastFlash >= flashMs) {
        lastFlash += flashMs;
        flashVisible = !flashVisible;
        if (--flashToggles == 0) flashVisible = true;   // always end with the text showing
        render();
    }
    if (scrolling && millis() - lastStep >= stepMs) {
        lastStep += stepMs;
        if (++offset >= stripLen) offset = -COLS;     // loop: run off the left, re-enter on the right
        render();
    }
}
