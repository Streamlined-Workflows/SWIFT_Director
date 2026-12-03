# Song analysis for the storyboard: faster-whisper (lyrics) and librosa (beats), CPU only.
FROM python:3.12-slim
RUN apt-get update && apt-get install -y --no-install-recommends ffmpeg libsndfile1 && rm -rf /var/lib/apt/lists/*
RUN pip install --no-cache-dir faster-whisper librosa soundfile
# Optional: separating the voice from the music (Demucs, CPU). Allowed to fail so the service still builds without it;
# the page then shows the option as unavailable, with the last lines of this step as the reason.
# No model file is in the image: it is fetched on first use.
# Demucs is installed without its dependency list, then given the packages its separation code imports. Its full list
# includes sphn, which is published for x86 Linux only and so cannot be installed on this server's ARM64 processor;
# nothing used here needs it.
RUN (pip install --no-cache-dir torch --index-url https://download.pytorch.org/whl/cpu \
     && pip install --no-cache-dir --no-deps demucs \
     && pip install --no-cache-dir einops julius pyyaml tqdm huggingface-hub safetensors \
     && python -c "import demucs.apply, demucs.pretrained") > /separation-install.log 2>&1 \
    || echo "Voice separation could not be installed. Everything else works."
WORKDIR /srv
COPY service.py .
CMD ["python", "service.py"]
