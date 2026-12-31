FROM runpod/pytorch:2.4.0-py3.11-cuda12.4.1-devel-ubuntu22.04

WORKDIR /app
RUN apt-get update \
    && apt-get install -y --no-install-recommends ffmpeg \
    && rm -rf /var/lib/apt/lists/*

COPY requirements.txt /app/requirements.txt
RUN python -m pip install --no-cache-dir -r /app/requirements.txt

# Fail the image build instead of the first request if torch is not compatible
# with voxcpm's @torch.jit.script usage (torch 2.16 removed torch.jit.script).
RUN python -c "import torch; print('torch', torch.__version__); assert hasattr(torch.jit, 'script'), 'torch.jit.script is missing - pin torch==2.5.1'; from voxcpm import VoxCPM; print('voxcpm import ok')"

COPY handler.py /app/handler.py
ENV PYTHONUNBUFFERED=1
CMD ["python", "-u", "/app/handler.py"]
