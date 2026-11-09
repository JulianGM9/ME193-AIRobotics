"""FingerCNN: 3 conv layers, each followed by ReLU and 2x2 max pooling, then one linear layer (DECISIONS.md D6, D15).

  input   1x72x128   one grayscale image, normalized
  conv1  16x72x128   16 filters of 5x5 look for edges and blobs
  pool1  16x36x64
  conv2  32x36x64    32 filters of 3x3 combine edges into finger edges and tips
  pool2  32x18x32
  conv3  64x18x32    64 filters of 3x3, each output sees a 24x24 px patch: about one finger
  pool3  64x9x16
  flatten   9216
  fc           7     one score (logit) per class: none, 0, 1, 2, 3, 4, 5
"""
import torch
import torch.nn as nn
import torch.nn.functional as F

from handlock.preprocess import INPUT_H, INPUT_W


class FingerCNN(nn.Module):
    def __init__(self, n_classes=7, dropout=0.3):
        super().__init__()
        self.conv1 = nn.Conv2d(1, 16, kernel_size=5, padding=2)  # padding keeps H and W unchanged
        self.conv2 = nn.Conv2d(16, 32, kernel_size=3, padding=1)
        self.conv3 = nn.Conv2d(32, 64, kernel_size=3, padding=1)
        self.pool = nn.MaxPool2d(2)  # keeps the largest of each 2x2 block: halves H and W, no weights
        self.drop = nn.Dropout(dropout)  # training only: zeroes 30% of the 9216 features at random
        self.fc = nn.Linear(64 * (INPUT_H // 8) * (INPUT_W // 8), n_classes)

    def forward(self, x, trace=None):
        """x: (batch, 1, 72, 128) -> logits (batch, 7). Pass a list as `trace` to record every layer's output."""
        steps = [("conv1+relu", lambda t: F.relu(self.conv1(t))), ("pool1", self.pool),
                 ("conv2+relu", lambda t: F.relu(self.conv2(t))), ("pool2", self.pool),
                 ("conv3+relu", lambda t: F.relu(self.conv3(t))), ("pool3", self.pool),
                 ("flatten", lambda t: torch.flatten(t, 1)), ("dropout", self.drop), ("fc", self.fc)]
        for name, step in steps:
            x = step(x)
            if trace is not None:
                trace.append((name, x))
        return x


LAYER_PARAMS = {"conv1+relu": "conv1", "conv2+relu": "conv2", "conv3+relu": "conv3", "fc": "fc"}


def layer_table(model):
    """[(layer, output shape without the batch dim, number of parameters)] for one input image."""
    trace = []
    model.eval()
    with torch.no_grad():
        model(torch.zeros(1, 1, INPUT_H, INPUT_W), trace)
    rows = [("input", (1, INPUT_H, INPUT_W), 0)]
    for name, out in trace:
        layer = getattr(model, LAYER_PARAMS[name]) if name in LAYER_PARAMS else None
        rows.append((name, tuple(out.shape[1:]), sum(p.numel() for p in layer.parameters()) if layer else 0))
    return rows
