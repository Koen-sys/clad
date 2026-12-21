FROM python:3.13-slim
# libgl1: required by the OpenCascade kernel (build123d) even without a display; libseccomp2: build sandbox (seccomp); calculix-ccx: simulation solver; the X/GL libs: the gmsh wheel
RUN apt-get update && apt-get install -y --no-install-recommends libgl1 libglu1-mesa libgomp1 libseccomp2 \
    calculix-ccx libxinerama1 libxcursor1 libxft2 libxfixes3 libxrender1 libfontconfig1 libopengl0 \
    && rm -rf /var/lib/apt/lists/*
WORKDIR /app
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt
COPY server ./server
COPY web ./web
COPY bin ./bin
COPY examples ./examples
ENV CLAD_HOST=0.0.0.0 CLAD_PORT=8801 CLAD_DATA=/data CLAD_WORK=/data/work CLAD_BUILD_TIMEOUT=120 CLAD_BUILD_MEM_MB=4096 CLAD_CCX=/usr/bin/ccx PYTHONUNBUFFERED=1 \
    CLAD_URL=http://127.0.0.1:8801 PATH="/app/bin:${PATH}"
RUN useradd -u 1000 -m clad && mkdir -p /data && chown clad /data
USER clad
EXPOSE 8801
HEALTHCHECK --interval=30s --timeout=5s CMD python -c "import urllib.request;urllib.request.urlopen('http://127.0.0.1:8801/healthz')"
CMD ["python", "-m", "server.serve"]
