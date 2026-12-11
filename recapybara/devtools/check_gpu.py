"""Checks that faster-whisper really runs on the GPU: python -m recapybara.devtools.check_gpu [model]"""
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))  # the project folder
from recapybara.app import setup_environment  # noqa: E402

setup_environment()

import ctranslate2  # noqa: E402
import numpy as np  # noqa: E402
from faster_whisper import WhisperModel  # noqa: E402

model_name = sys.argv[1] if len(sys.argv) > 1 else "small"
print("CUDA устройств:", ctranslate2.get_cuda_device_count())
print("Типы вычислений на CUDA:", ctranslate2.get_supported_compute_types("cuda"))

audio = (np.random.randn(16000 * 10) * 0.01).astype(np.float32)
for device, ctype in (("cuda", "int8_float16"), ("cpu", "int8")):
    try:
        t = time.time()
        model = WhisperModel(model_name, device=device, compute_type=ctype)
        print(f"\n[{device}] модель {model_name} загружена за {time.time() - t:.1f} с")
        for i in range(2):
            t = time.time()
            segments, info = model.transcribe(audio, language="ru", beam_size=5)
            list(segments)
            print(f"[{device}] 10 с аудио распознаны за {time.time() - t:.2f} с")
        del model
    except Exception as e:  # noqa: BLE001
        print(f"[{device}] ОШИБКА: {e}")
print("\nЕсли [cuda] работает и заметно быстрее [cpu], GPU используется.")
