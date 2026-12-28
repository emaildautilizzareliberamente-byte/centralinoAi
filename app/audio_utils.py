"""Utility di resampling audio PCM 16-bit e registrazione WAV locale."""

import wave
from pathlib import Path
import numpy as np
from scipy.signal import butter, resample_poly, sosfilt


class StreamDownsampler24to8:
    """Downsampler stateful 24 kHz -> 8 kHz (3:1) senza click ai bordi dei chunk."""

    def __init__(self) -> None:
        self._sos = butter(4, 3400.0, btype="low", fs=24000.0, output="sos")
        self._zi = np.zeros((self._sos.shape[0], 2), dtype=np.float64)
        self._carry = np.empty(0, dtype=np.float64)
        self._byte_rem = b""

    def reset(self) -> None:
        self._zi.fill(0.0)
        self._carry = np.empty(0, dtype=np.float64)
        self._byte_rem = b""

    def process(self, pcm24k: bytes) -> bytes:
        if not pcm24k:
            return b""
        data = self._byte_rem + pcm24k
        usable_bytes = len(data) - (len(data) % 2)
        self._byte_rem = data[usable_bytes:]
        if usable_bytes == 0:
            return b""

        samples = np.frombuffer(data[:usable_bytes], dtype=np.int16).astype(np.float64)
        filtered, self._zi = sosfilt(self._sos, samples, zi=self._zi)

        if self._carry.size:
            filtered = np.concatenate([self._carry, filtered])

        usable_len = len(filtered) - (len(filtered) % 3)
        self._carry = filtered[usable_len:]
        if usable_len == 0:
            return b""

        decimated = filtered[:usable_len:3]
        return np.clip(decimated, -32768, 32767).astype(np.int16).tobytes()


def resample_pcm16(pcm_bytes: bytes, src_rate: int, dst_rate: int) -> bytes:
    """Converte audio PCM 16-bit signed LE mono da src_rate a dst_rate."""
    if not pcm_bytes or src_rate == dst_rate:
        return pcm_bytes

    samples = np.frombuffer(pcm_bytes, dtype=np.int16)
    if samples.size == 0:
        return b""

    # Rapporti esatti per i tassi telefonici usati con Gemini Live
    if src_rate == 8000 and dst_rate == 16000:
        up, down = 2, 1
    elif src_rate == 24000 and dst_rate == 8000:
        up, down = 1, 3
    elif src_rate == 16000 and dst_rate == 8000:
        up, down = 1, 2
    else:
        from math import gcd
        g = gcd(src_rate, dst_rate)
        up = dst_rate // g
        down = src_rate // g

    resampled = resample_poly(samples.astype(np.float32), up, down)
    resampled = np.clip(resampled, -32768, 32767).astype(np.int16)
    return resampled.tobytes()


class CallRecorder:
    """Salva la registrazione mono 8 kHz PCM 16-bit della chiamata su disco."""

    def __init__(self, path: Path, sample_rate: int = 8000):
        self.path = path
        self.sample_rate = sample_rate
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self._wav = wave.open(str(self.path), "wb")
        self._wav.setnchannels(1)
        self._wav.setsampwidth(2)  # 16-bit
        self._wav.setframerate(sample_rate)
        self._closed = False

    def write_pcm8k(self, pcm_bytes: bytes) -> None:
        if not self._closed and pcm_bytes:
            self._wav.writeframesraw(pcm_bytes)

    def close(self) -> None:
        if not self._closed:
            self._closed = True
            self._wav.close()


class DynamicEnvironmentAmbiance:
    """Generatore di ambienti dinamici (ufficio, strada/traffico, bar/caffè, stazione) con filtri acustici dedicati."""

    def __init__(self, sample_rate: int = 8000, duration_sec: int = 10):
        self.sample_rate = sample_rate
        total_samples = sample_rate * duration_sec

        # Generatori di rumore di base differenti per ogni ambiente per evitare lo stesso timbro
        np.random.seed(101)
        white_office = np.random.normal(0, 3000, size=total_samples)
        np.random.seed(202)
        pink_street = np.cumsum(np.random.normal(0, 2000, size=total_samples)) # più cupo e rombante (simile a motori)
        np.random.seed(303)
        brown_cafe = np.cumsum(np.cumsum(np.random.normal(0, 1000, size=total_samples))) # mormorio diffuso
        np.random.seed(404)
        blue_station = np.diff(np.random.normal(0, 2500, size=total_samples + 1)) # aspro / annunci

        sos_office = butter(2, 600.0, btype="low", fs=sample_rate, output="sos")
        sos_street = butter(2, [40.0, 400.0], btype="bandpass", fs=sample_rate, output="sos") # rombo cupo motore
        sos_cafe = butter(2, [400.0, 3000.0], btype="bandpass", fs=sample_rate, output="sos") # brusio voci
        sos_station = butter(2, [200.0, 3500.0], btype="bandpass", fs=sample_rate, output="sos") # eco stazione

        self.buffers = {
            "office": sosfilt(sos_office, white_office).astype(np.float32) * 12.0,
            "street": sosfilt(sos_street, pink_street).astype(np.float32) * 30.0,
            "cafe": sosfilt(sos_cafe, brown_cafe).astype(np.float32) * 22.0,
            "station": sosfilt(sos_station, blue_station).astype(np.float32) * 25.0,
            "quiet": np.zeros(total_samples, dtype=np.float32)
        }
        self.indices = {env: 0 for env in self.buffers}
        self.current_environment = "office"

    def set_environment(self, env_name: str) -> None:
        if env_name in self.buffers:
            self.current_environment = env_name
            logger.info("Ambiente sonoro dinamico cambiato in: %s", env_name)

    def get_chunk(self, num_samples: int) -> np.ndarray:
        buf = self.buffers.get(self.current_environment, self.buffers["office"])
        idx = self.indices[self.current_environment]

        if idx + num_samples <= len(buf):
            chunk = buf[idx : idx + num_samples]
            self.indices[self.current_environment] += num_samples
        else:
            overflow = (idx + num_samples) - len(buf)
            chunk = np.concatenate([buf[idx:], buf[:overflow]])
            self.indices[self.current_environment] = overflow
        return chunk


OfficeAmbianceGenerator = DynamicEnvironmentAmbiance



