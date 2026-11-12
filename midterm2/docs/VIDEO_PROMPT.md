# Prompt for planning the stop-motion video

Paste everything below the line into a new chat on claude.ai. Upload the images listed in "Visuals I can show" with it.

---

I'm a student in a neural networks course. For my midterm, I built a lock that opens when I show a code with my fingers under a webcam. A convolutional neural network I wrote from scratch in PyTorch counts my fingers. Now I need to make a **stop-motion video, under 2 minutes, with my own voiceover**, explaining how my neural network works.

**What I want from you:**
1. **Help me pick a stop-motion medium.** I haven't chosen one. Suggest 3–4 options that suit explaining a CNN: for example paper cut-outs, LEGO, a whiteboard, sticky notes or beads on a grid. Give the pros and cons of each, and how long each takes to animate for a 2-minute video.
2. **Plan the video as a shot list**, with seconds per scene, what is physically on screen, and what moves. It must fit in under 2 minutes. Most of the time goes to **how the CNN works** and **how it was trained**. The lock, hardware, limitations and extension get at most a few seconds as framing. Don't try to cover everything below; choose what explains best.
3. **Help me write the voiceover in my own words.** Draft it in plain, spoken language at a calm pace. Under 2 minutes is about 250–280 words. Then ask me to rephrase parts in my own voice. Explain each technical term the first time it appears.
4. **Check my understanding** with a few questions as we go, so I can explain the video confidently.

Ask me questions before you plan if anything is unclear. Below are the facts about my project. Use the real numbers.

## The system in one paragraph
A webcam on a stand looks straight down at a white sheet inside a lock box. I press a button, then show 8 digits with my hand (1–5 fingers each), clearing my hand from the view between digits. An **Arduino UNO Q** runs everything:
- Its Linux side reads the camera and runs my network about 15 times a second.
- Its microcontroller side drives the LED matrix, which shows the digits as I enter them, the button, and a servo that opens the box.

A digit counts only when the network gives the same answer for **8 frames in a row, each at least 85% confident**. The lock reads all 8 digits before saying yes or no, so it never reveals which digit was wrong. Three wrong codes trigger a 30 s lockout, which doubles each time.

## The network: FingerCNN, 109,575 learned numbers
The input is one grayscale image, 96 × 128 pixels (height × width), normalized to mean 0 and std 1. Every convolution is followed by ReLU (negatives become 0), then 2 × 2 max pooling (keep the largest of each 2 × 2 block, halving height and width).

| Layer | What it does | Output shape (channels × H × W) | Parameters |
|---|---|---|---|
| input | grayscale photo | 1 × 96 × 128 | 0 |
| conv1 + ReLU | 16 filters, 5 × 5 | 16 × 96 × 128 | 416 (16 × 5 × 5 weights + 16 biases) |
| pool1 | 2 × 2 max | 16 × 48 × 64 | 0 |
| conv2 + ReLU | 32 filters, 3 × 3, each looks at all 16 channels | 32 × 48 × 64 | 4,640 (32 × 3 × 3 × 16 + 32) |
| pool2 | 2 × 2 max | 32 × 24 × 32 | 0 |
| conv3 + ReLU | 64 filters, 3 × 3 × 32 | 64 × 24 × 32 | 18,496 (64 × 3 × 3 × 32 + 64) |
| pool3 | 2 × 2 max | 64 × 12 × 16 | 0 |
| flatten | lay the 64 × 12 × 16 grid out as one long list | 12,288 | 0 |
| dropout 30% | training only: randomly zero 30% of values | 12,288 | 0 |
| linear (fc) | one weighted sum per class | 7 | 86,023 (12,288 × 7 + 7) |
| softmax | turns the 7 scores (logits) into probabilities | 7 | 0 |

- **The 7 classes** are: none (empty sheet), 0 (a fist), 1, 2, 3, 4, 5.
- **The layers build on each other.** conv1 finds edges and blobs, conv2 combines them into finger edges and fingertips, and conv3 sees patches about one finger wide.
- **Pooling** shrinks the image and makes the network care less about the exact position of a feature.
- **Most of the parameters are in the last layer:** the linear layer holds 79% of all parameters, while the three conv layers together hold only 23,552. This is because a filter is reused at every position in the image.
- **The design follows my professor's hint:** 3 conv layers of different sizes, pooling after each, then one linear layer.

## How it was trained
- **Data:** I recorded 7 sessions with this exact webcam, using different hands and lighting. Each image is the cropped view, saved at 120 × 160 grayscale.
  - The final model trained on **3,052 images**: none 360, 0 431, 1 424, 2 447, 3 529, 4 433, 5 428. I collected extra 3s because my professor warned 3 is hardest.
  - **Test set:** one whole session (516 images) was locked away and scored only once at the end. I split by session, not by random images, so the test is honest: it is a new day and new lighting, not near-copies of training photos.
- **Data augmentation:** random changes to each training image every time it is shown, so the network sees more variety than I photographed:
  - rotation up to ±20°;
  - shift and zoom up to ±10%;
  - a left-right mirror half the time;
  - brightness curves (gamma 0.7–1.4);
  - blur 20% of the time;
  - pixel noise;
  - an uneven light field (up to ±40%) 70% of the time.

  Too much hurt: at ±40° rotation, 4s looked like 5s and class 4 accuracy fell to almost 0%. Augmentation must never turn one class into another.
- **Loss:** cross-entropy, because this is classification. It is −log of the probability the network gives the correct class, so being confidently wrong costs a lot.
- **Optimizer:** Adam, learning rate 0.001, weight decay 0.0001, batches of 64 images, 25 epochs (25 passes over all the data). It took 149 s on my laptop (M1 Mac, GPU).
- **Each training step:**
  1. Forward pass: get the predictions.
  2. Compute the loss.
  3. `loss.backward()`: backpropagation computes how much each of the 109,575 numbers affected the loss (the gradient).
  4. `optimizer.step()`: move every number a small step downhill.
  5. Zero the gradients.

  **Earlier in the course** I did gradient descent by hand on one ReLU neuron, fitting m and b. This is the same idea with 109,575 knobs instead of 2.
- **Results:**
  - **Training images:** 97.5%.
  - **Leave-one-session-out cross-validation** (each session scored by a model that never saw it): 84.9%.
  - **Final locked test session: 92.2%.** Per class: none 100, 0 100, 1 86, 2 79, 3 89, 4 92, 5 100 (%).
- **Errors** are almost all **off by one finger**: 2 → 3 (13 images), 3 → 4 (8), 4 → 5 (7). In cross-validation, **3 and 4 were hardest**, mostly confused with each other: 3 scored 47% on one unseen session.
- **Why the lock is more reliable than 92%:** frames with at least 85% confidence are right **95.7%** of the time, and the lock needs 8 of those in a row.

## Visuals I can show (I'll upload these)
- `feature_maps_3.png`: one "3" passing through the network. You see the input, 8 channels after each conv and pool layer (fingers turn into bright bars, then into small blobs), and the final softmax bar chart (3 at 99%). Also `feature_maps_0.png` and `feature_maps_5.png`.
- `filters_conv1.png`: the 16 learned 5 × 5 filters of the first layer, red for positive weights and blue for negative.
- `augmentation_grid.png`: one photo with many random augmentations.
- `curves.png`: training loss and accuracy per epoch for the final model (training data only; the final model used every non-test session for training).
- `confusion_test.png`, `per_class_test.png`, `mistakes_test.png`: test results and the images it got wrong.

## Brief context, if a few seconds of it helps
- **Mac vs UNO Q:**
  - One network pass takes 0.34 ms on the Mac and 6.7 ms on the board, about 20× slower.
  - Both machines give identical answers (92.2% on the test).
  - The board runs about 15 frames per second; the camera, not the network, is the bottleneck.
- **Limitations:**
  - It saw a blank sheet as "1" with 99.8% confidence: confidence is not certainty.
  - It learned a **shortcut**, "a hand high in the picture means 1", so a fist held too high read as 1.
  - It confuses 3 and 4 by one finger.
  - It is sensitive to lighting.
  - All the data is my hands, recorded on one day.
- **Extension:** each confirmed digit plays a note or chord in GarageBand over Wi-Fi, so entering the code plays the opening of C418's "Minecraft". A held fist deletes the last digit.
