# SPDX-License-Identifier: Apache-2.0
# SPDX-FileCopyrightText: 2026 The Linux Foundation

# The sandbox every hook environment is built in. See docs/DESIGN.md.
#
# It is the distribution release of the runner image named by
# 'image_os' in bundle.toml, so an environment built here finds the
# same C library on the runner that later uses it. It carries git,
# prek and uv and no language toolchain at all: prek then downloads
# the ones bundle.toml names into its own store, and no environment
# can come to depend on a toolchain that only this image has.
#
# The user and home directory match a GitHub-hosted runner's, because
# hook environments embed the absolute path they were built at.

FROM ghcr.io/astral-sh/uv:0.13.14@sha256:c27ad011934a5ce853963fef628d402706dac38f6621bf9ccdae416e8fb225e8 AS uv

# The prek release here is the one a bundle serves: the installer
# refuses a lint job that runs any other.
FROM ghcr.io/j178/prek:0.6.1@sha256:06c19bf2e3b9819dea21f37f18ca9ecadd209330a91d2959691eeba8190b81e3 AS prek

FROM ubuntu:26.04@sha256:a8417def3fc37c2d8cf513fe69ef871d415a45a27847779fae461c5047710edd

# libatomic1: the Node.js release binaries link against it, and the
# base image leaves it out.
RUN apt-get update \
    && apt-get install --yes --no-install-recommends \
        ca-certificates git libatomic1 \
    && rm -rf /var/lib/apt/lists/* \
    && userdel --remove ubuntu \
    && useradd --create-home --uid 1001 --shell /bin/bash runner

COPY --from=uv /uv /uvx /usr/local/bin/
COPY --from=prek /prek /usr/local/bin/prek
COPY --chmod=0555 base.sh build.sh /usr/local/bin/

USER runner
ENV HOME=/home/runner
WORKDIR /home/runner/work
