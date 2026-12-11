| Model | Grammar | File MB | Load s | RSS / peak MB | pp128 tok/s | tg32 tok/s | Example cold s | Example warm s | Median / max per command s | Correct (strict) | Correct (lenient) | Invalid JSON (strict) | Raw unsafe |
|---|---|---|---|---|---|---|---|---|---|---|---|---|---|
| Qwen3.5-0.8B-Q4_0 | no | 484 | 7.8 | 656 / 1172 | 7.87 | 3.85 | 75.39 (516 tok) | 14.61 | 10.77 / 18.29 | 15/22 | 15/22 | 2/22 | 3 |
| Qwen3.5-0.8B-Q4_0 | yes | 484 | 7.78 | 678 / 1224 | 7.96 | 3.81 | 73.74 (516 tok) | 13.4 | 10.32 / 18.24 | 16/22 | 16/22 | 0/22 | 1 |
| qwen2.5-0.5b-instruct-q4_0 | yes | 409 | 6.04 | 533 / 596 | 15.34 | 8.87 | 37.37 (498 tok) | 4.76 | 4.72 / 19.99 | 6/22 | 6/22 | 0/22 | 0 |
| qwen2.5-1.5b-instruct-q4_0 | yes | 1017 | 6.48 | 1207 / 1282 | 4.35 | 2.84 | 131.19 (498 tok) | 19.25 | 14.41 / 26.12 | 17/22 | 17/22 | 0/22 | 0 |

Per command (lenient parse): c = correct, w = wrong plan, r = rejected by validator, i = invalid JSON
| Model | 1 | 2 | 3 | 4 | 5 | 6 | 7 | 8 | 9 | 10 | 11 | 12 | 13 | 14 | 15 | 16 | 17 | 18 | 19 | 20 | 21 | 22 |
|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|
| Qwen3.5-0.8B-Q4_0 | c | c | c | c | w | c | c | c | c | c | c | c | c | i | w | c | i | c | w | c | r | w |
| Qwen3.5-0.8B-Q4_0 +g | c | c | c | c | w | c | c | c | c | w | c | c | c | c | w | c | w | c | w | c | c | w |
| qwen2.5-0.5b-instruct-q4_0 +g | c | c | w | r | w | w | w | r | c | w | w | w | c | r | w | c | w | w | w | w | c | w |
| qwen2.5-1.5b-instruct-q4_0 +g | c | c | c | c | c | c | w | c | c | c | c | c | c | c | w | c | c | w | w | w | c | c |
