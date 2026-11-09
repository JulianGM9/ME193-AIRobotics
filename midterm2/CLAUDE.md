# Project: Hand-Gesture Neural Network Lock (Arduino UNO Q)

## Who I am and what this is
I'm a student building a midterm project for a course on neural networks. The goal is a safe that unlocks when I show a 3-digit code using finger counts (1–5) under a webcam. The neural network that counts fingers must be built **from scratch in PyTorch** (no pretrained models, no transfer learning). I've already completed the math/gradient-descent portion of the assignment and I already have a physical design for the lock box. I need your help designing, programming, and understanding the neural network and the software.

I'm comfortable with Python, the terminal, Git/GitHub, and VS Code. **But the point of this project is for me to UNDERSTAND neural networks**, so you are as much a teacher as a programmer here.

## How I want you to work with me
1. **Plan before building.** Begin with a full planning phase for the entire system (see Phase 0). Do not write project code until I approve the plan.
2. **Explain every decision.** Before you write code for a component, tell me what you're about to build, why you chose that approach, what the alternatives were, and the trade-offs. After writing it, walk me through the important parts. Use plain language first, then the technical terms.
3. **Teach the neural network concepts as we hit them**: convolution, kernels/filters, channels, stride/padding, pooling, activation functions (ReLU), flattening, linear layers, logits, softmax, cross-entropy loss, backpropagation, gradient descent/optimizers, learning rate, epochs, batches, overfitting, data augmentation, train/validation/test splits, and confusion matrices. Connect these back to the single-neuron gradient descent work I already did (fitting m and b with a ReLU) whenever you can.
4. **Show tensor shapes.** For the model, write out the tensor shape after every layer and the number of parameters in each layer. I'll need this later to explain the network in a stop-motion video.
5. **Use checkpoints.** At the end of each phase, summarize what we built, what I should understand, and ask me to sign off before moving on. Now and then, ask me a quick question to check that I understood a key concept.
6. **Keep a running log.** Maintain `docs/DECISIONS.md` (every design decision and why), and `docs/RESULTS.md` (accuracy numbers, plots, confusion matrices, timing measurements, problems we hit and how we fixed them). I'll use these for my write-up and video.
7. **Commit to Git** at the end of each phase with clear commit messages. Ask me about the GitHub repo setup during Phase 0.

## Hardware and environment
- **Computer:** MacBook with an M1 chip. Use PyTorch's MPS backend for training where it helps, with a CPU fallback.
- **Camera:** A USB-A webcam labeled "Full HD webcam." **I must use this webcam only. NEVER use the MacBook's built-in camera or my phone.** Help me reliably select the correct camera index in OpenCV and verify it's the external webcam.
- **Camera setup:** I'm building a stand so the webcam looks straight down at a blank surface where I insert my hand. It's a fixed distance, so there's no zoom variation. We should crop to a fixed region of interest so the images are small and consistent.
- **Lock hardware:** A servo does the unlocking. There's also a push button and LEDs.
- **Final target:** An **Arduino UNO Q**, deployed as an app in **Arduino App Lab**. Please check the current Arduino documentation for the UNO Q / App Lab rather than relying on memory. As I understand it, the board has a Linux side (for Python, the camera, and inference) and a microcontroller side (for the button, LEDs, and servo) that talk to each other, but confirm how this actually works.
- **Reference project:** I have another project in this workspace that successfully used PyTorch. Look at it early to reuse setup patterns that worked, but build this project's network fresh.

## Hard rules from my professor
- Build the CNN from scratch in PyTorch.
- Use the same webcam for training data, computer testing, and UNO Q deployment.
- **Do NOT train on the UNO Q.** Train on the Mac and move the trained model over.
- Everything must work on the computer + webcam first. Only after I sign off on that do we move to the UNO Q.

## Professor's hints (use as a starting point, but explain the reasoning)
- She used **3 convolutional layers of different sizes, with pooling after each one**, then a **linear layer** reducing to **6 output classes** (0–5 fingers), trained with **cross-entropy loss** (because this is classification, not regression).
- **Data augmentation** (rotations, shifts) to enlarge the dataset improved accuracy noticeably.
- A fixed camera stand and a marked region on the desk meant smaller images and no zoom issues.
- **The number 3 was the hardest to classify correctly.** Pay special attention to per-class accuracy.

## Phases

### Phase 0 — Planning (no project code yet)
Walk me through a complete plan for the whole system:
- A system diagram (ASCII or Mermaid) showing camera → preprocessing → model → lock logic → hardware, for both the **computer version** and the **UNO Q version**.
- Proposed repo/folder structure.
- Data collection plan: how many images per class, how to vary them (lighting, hand angle, left vs. right hand, position within the region, different people if I can recruit them), and how to split train/val/test so we don't fool ourselves (for example, splitting by capture session, not randomly by image).
- Discuss with me what class "0" should mean (closed fist? no hand?) and whether we need an extra "no hand" class.
- Model architecture proposal, with tensor shapes and parameter counts.
- Lock logic as a **state machine** (idle → button pressed → LEDs on → read digit 1 → digit 2 → digit 3 → unlock or stay locked), including how we decide a digit is "confirmed" (e.g., the same prediction held for N frames above a confidence threshold), timeouts, and what happens after failed attempts.
- How the servo, button, and LEDs work during the **computer phase**. Lay out the options (e.g., keyboard/on-screen simulation vs. driving the real hardware through the UNO Q over USB) and help me choose.
- Deployment plan for the UNO Q: model export format, what inference libraries run there, how to keep preprocessing identical, and risks. Note that the webcam is USB-A, so check what adapter/hub the UNO Q needs.
- A list of risks and unknowns.
- Ask me: my deadline, and my GitHub repo situation.

### Phase 1 — Environment and camera
Set up a virtual environment, install PyTorch (with MPS), OpenCV, etc. Write a small script that lists cameras, confirms we're using the external webcam, and shows a live preview with the region-of-interest box drawn on it.

### Phase 2 — Data collection tool
Build a capture tool: live preview, press a key (0–5) to save the cropped ROI image into the right class folder, show running counts per class, and record metadata (session, whose hand, lighting). Explain why each preprocessing choice (size, grayscale vs. color, normalization) matters.

### Phase 3 — Model and training
Build the CNN, dataset/dataloader, augmentation pipeline, and training loop. Explain the training loop line by line: forward pass, loss, `loss.backward()` (backpropagation), `optimizer.step()` (gradient descent), zeroing gradients. Relate it to my m & b gradient descent exercise. Save plots of training/validation loss and accuracy per epoch, a confusion matrix, per-class accuracy, and a grid of augmented image examples (useful for my video). Save the model and the exact preprocessing settings.

### Phase 4 — Live recognition demo
A live webcam app that shows the predicted finger count and confidence in real time. Help me test it, identify weak classes, and iterate (more data, more augmentation, architecture tweaks). Record each iteration's results in `docs/RESULTS.md`.

### Phase 5 — The lock on the computer
Implement the state machine. **The unlock code is NOT decided yet.** I'll choose it after seeing per-class accuracy (for example, I may avoid digits the model struggles with). Make the code easy to set in a config file and help me choose it using the data. Log every attempt (predictions, confidences, result).
**Checkpoint:** I must sign off that the lock opens only for my code using the computer before we continue.

### Phase 6 — Port to the UNO Q / App Lab
Export the trained model, build the App Lab app (camera + inference on the Linux side; button, LEDs, and servo on the microcontroller side), and make sure preprocessing exactly matches the computer version. **Measure and record** a comparison between the Mac and the UNO Q: inference time per frame, frame rate, accuracy on the same test images, startup time, and any problems. I need this to answer "How did your UNO Q setup compare with your computer?"

### Phase 7 — Going beyond the requirements
After the core lock works (don't build this earlier), brainstorm ideas for a feature we didn't do in class. My current idea is a **Dance Dance Revolution–style game mode**, where finger counts map to arrows (e.g., 1 = left, 2 = right, …) and the player has to match falling prompts in time. Give me 4–6 other ideas too, with a difficulty and time estimate for each. Some directions to consider: showing what the convolution filters "see" (feature map visualization), a live confidence display, a training mode that lets a new person add their hand to the dataset, or making the lock harder to fool. We'll discuss and pick one together, then build it.

### Phase 8 — Handoff prompt for the stop-motion video
Once I confirm everything is working, generate a prompt I can paste into a chat with Claude (claude.ai) to help me plan a **stop-motion video with my own voiceover** explaining how my neural network works (including convolution and pooling). The prompt should include:
- A plain-language summary of the full system and the lock policy.
- The final model architecture, with tensor shapes and parameter counts at every layer.
- How training worked: dataset size per class, augmentation used, loss function, optimizer, learning rate, epochs, final accuracy, per-class accuracy, and confusion-matrix highlights (especially for 3).
- Paths to useful visuals in the repo (sample images, augmented examples, loss curves, confusion matrix, feature maps if we made them).
- The computer vs. UNO Q comparison numbers.
- The limitations we observed during testing (I'll need at least 4 for my write-up).
- A description of the extension feature we built.
- A note that I haven't chosen a stop-motion medium yet and want help deciding, plus help writing a voiceover script in my own words, and help answering my midterm questions: (1) the lock policy, (2) limitations, (3) how the neural net works, (4) UNO Q vs. computer.
