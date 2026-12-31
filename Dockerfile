# Bambu Studio for the print window, collected on the Ubuntu release it is built for, then carried over with its libraries
FROM ubuntu:24.04 AS slicer
RUN apt-get update && apt-get install -y --no-install-recommends ca-certificates curl \
    libwebkit2gtk-4.1-0 libgtk-3-0t64 libgl1 libegl1 libglu1-mesa libgstreamer1.0-0 libgstreamer-plugins-base1.0-0 \
    libgstreamer-gl1.0-0 libfontconfig1 libsecret-1-0 libsoup-3.0-0
COPY tools/install_slicer.sh /src/tools/
RUN bash /src/tools/install_slicer.sh --all-libs /slicer

# CalculiX (simulation solver): Debian 13 has no calculix-ccx package any more, so it comes from the same pinned conda-forge
# packages as local mode's sim pack (tools/local/ccx-lock.txt, checksums checked); the program finds its libraries via $ORIGIN
FROM python:3.13-slim-trixie AS ccx
RUN apt-get update && apt-get install -y --no-install-recommends ca-certificates zstd && rm -rf /var/lib/apt/lists/*
COPY tools/local/conda.py tools/local/ccx-lock.txt /src/
RUN python -c "import sys; sys.path.insert(0, '/src'); import conda; from pathlib import Path; conda.environment(Path('/src/ccx-lock.txt'), Path('/opt/ccx'), Path('/tmp/conda'))" \
    && /opt/ccx/bin/ccx -v | head -n 3 && rm -rf /tmp/conda /opt/conda-info

FROM python:3.13-slim-trixie
# libgl1: required by the OpenCascade kernel (build123d) even without a display; libseccomp2: build sandbox (seccomp); the X/GL libs: the gmsh wheel;
# libatomic1: pyluxcore (renders and video)
RUN apt-get update && apt-get install -y --no-install-recommends libgl1 libglu1-mesa libgomp1 libatomic1 libseccomp2 \
    fontconfig libxinerama1 libxcursor1 libxft2 libxfixes3 libxrender1 libfontconfig1 libopengl0 \
    && rm -rf /var/lib/apt/lists/*
WORKDIR /app
COPY requirements.txt requirements-render.txt ./
# pyluxcore (renders) without its unused CUDA helper package; imageio-ffmpeg (MP4 clips) brings its own ffmpeg program
RUN pip install --no-cache-dir -r requirements.txt && pip install --no-cache-dir --no-deps -r requirements-render.txt \
    && python -c "import pyluxcore"    # fails the build when a system library of the renderer is missing
COPY --from=slicer /slicer ./slicer
COPY --from=ccx /opt/ccx /opt/ccx
COPY LICENSE ./LICENSES/clad.txt
COPY server ./server
COPY web ./web
COPY bin ./bin
COPY examples ./examples
ENV CLAD_HOST=0.0.0.0 CLAD_PORT=8801 CLAD_DATA=/data CLAD_WORK=/data/work CLAD_BUILD_TIMEOUT=120 CLAD_BUILD_MEM_MB=4096 CLAD_CCX=/opt/ccx/bin/ccx PYTHONUNBUFFERED=1 \
    CLAD_URL=http://127.0.0.1:8801 PATH="/app/bin:${PATH}"
ENV CLAD_GEN_MEM_MB=2560 CLAD_GEN_TIMEOUT=1800 CLAD_GEN_MAX_CELLS=300000 CLAD_GEN_THREADS=4
ENV CLAD_RENDER_THREADS=4 CLAD_RENDER_MEM_MB=2048 CLAD_RENDER_TIMEOUT=600
ENV CLAD_SLICER=/app/slicer CLAD_SLICE_PARALLEL=2 CLAD_SLICE_MEM_MB=3072 CLAD_SLICE_TIMEOUT=900
RUN useradd -u 1000 -m clad && mkdir -p /data && chown clad /data
USER clad
VOLUME /data
EXPOSE 8801
HEALTHCHECK --interval=30s --timeout=5s --start-period=60s CMD python -c "import urllib.request;urllib.request.urlopen('http://127.0.0.1:8801/healthz')"
CMD ["python", "-m", "server.serve"]
