# The Rust sandbox image: rust:1.100-slim-trixie (rustc and cargo 1.100.1, with gcc and libc6-dev for
# linking) plus what the verifier needs, copied from pca-sandbox:dev: Python 3.12 with its stdlib and pytest,
# git (verify() applies patches with `git apply`) and ps with its libproc2. The one rustup download is the
# clippy component (allowed by SK, 2026-12-02), so tier 3 runs cargo check and cargo clippy; there is no
# rustfmt. The only apt packages are g++, pkg-config, libssl-dev and make (allowed by SK, 2026-12-05,
# PLAN.md): crates such as fd, toml and config-rs need a C++ compiler, pkg-config, OpenSSL's headers or make
# (fd's tikv-jemalloc-sys) to build their dependencies.
#
# Measured 2026-12-01/02: both images are Debian 13 (trixie); a throwaway build of exactly these copies
# imported pca.sandbox.verify with PCA's src mounted and ran `git version 2.47.3` and `ps -e` with no
# missing library. The RUN after the copies repeats those checks, so a broken copy fails the build.
#
# Built and stamped by pca.lang.cargo_env.build_base() with the repository root as the context: tag
# pca-rust:dev, label pca.stamp = a hash of the sandbox recipe stamp, this file and docker/entrypoint.sh.
FROM pca-sandbox:dev AS py

FROM rust:1.100-slim-trixie
COPY --from=py /usr/local/bin/python3.12 /usr/local/bin/python3.12
COPY --from=py /usr/local/lib/libpython3.12.so.1.0 /usr/local/lib/libpython3.12.so.1.0
COPY --from=py /usr/local/lib/python3.12 /usr/local/lib/python3.12
COPY --from=py /usr/bin/git /usr/bin/git
COPY --from=py /usr/bin/ps /usr/bin/ps
# libproc2.so.0 is a link to libproc2.so.0.0.2 and the glob copies both. The directory is the build
# machine's multiarch triplet (aarch64-linux-gnu on the Mac).
COPY --from=py /usr/lib/*-linux-gnu/libproc2.so.0* /usr/local/lib/
RUN ln -s python3.12 /usr/local/bin/python3 \
 && ln -s python3 /usr/local/bin/python \
 && ldconfig \
 && python -c "import xml.etree.ElementTree, json, subprocess, resource, pytest; print('python ok')" \
 && git --version \
 && ps -e > /dev/null && echo "ps ok"

# As root, into the image's own RUSTUP_HOME, before RUSTUP_AUTO_INSTALL=0 and the switch to runner. The
# version line fails the build if the component did not install.
RUN rustup component add clippy && cargo clippy --version

# As root, after the clippy layer so a rebuild reuses it. The version lines fail the build if a package is
# missing; the package lists are removed so the layer holds only the installed files.
RUN apt-get update \
 && apt-get install -y --no-install-recommends g++ pkg-config libssl-dev make \
 && rm -rf /var/lib/apt/lists/* \
 && g++ --version | head -1 \
 && pkg-config --modversion openssl \
 && make --version | head -1

# The same marker text as docker/Dockerfile: verify() refuses to run without /etc/pca-sandbox.
RUN printf 'pca sandbox image\nbuilt from docker/Dockerfile\n' > /etc/pca-sandbox

# Never root, the same user as docker/Dockerfile.
RUN useradd --create-home --uid 1000 runner
# A rust-toolchain(.toml) that names another toolchain fails instead of downloading it. Measured with this
# set: `error: toolchain '1.80.0-aarch64-unknown-linux-gnu' is not installed`.
ENV RUSTUP_AUTO_INSTALL=0
USER runner
WORKDIR /repo
# PYTHONPATH so `python -m pca.sandbox.verify_cli` resolves, as in docker/Dockerfile.
ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1 PYTHONPATH=/repo/src

COPY --chmod=0755 docker/entrypoint.sh /usr/local/bin/entrypoint.sh
ENTRYPOINT ["/usr/local/bin/entrypoint.sh"]
CMD ["python", "-m", "pytest", "-p", "no:cacheprovider", "src/pca/sandbox", "src/pca/audit"]
