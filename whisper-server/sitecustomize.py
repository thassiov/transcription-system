# sitecustomize.py - runs automatically before any Python imports
# Fix PyTorch 2.6+ weights_only default change

import torch
import torch.serialization

_original_load = torch.serialization.load

def _patched_load(*args, **kwargs):
    if 'weights_only' not in kwargs:
        kwargs['weights_only'] = False
    return _original_load(*args, **kwargs)

torch.serialization.load = _patched_load
torch.load = _patched_load

print("[sitecustomize] Patched torch.load to use weights_only=False")
