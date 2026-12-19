import asyncio
import io
import wave

from talkies.tts import encode_audio


def test_buffered_wav_declares_the_correct_frame_count():
    samples = b"\x00\x00\xff\x7f\x00\x80"
    data, content_type = asyncio.run(encode_audio(samples, 24000, "wav"))

    assert content_type == "audio/wav"
    with wave.open(io.BytesIO(data), "rb") as wav:
        assert wav.getframerate() == 24000
        assert wav.getnchannels() == 1
        assert wav.getsampwidth() == 2
        assert wav.getnframes() == 3
        assert wav.readframes(3) == samples
