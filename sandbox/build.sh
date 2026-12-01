#!/usr/bin/env bash
# SPDX-License-Identifier: Apache-2.0
# SPDX-FileCopyrightText: 2026 The Linux Foundation

# One build: install the hook environment of the configuration on
# standard input. This is where a hook repository's own install code
# runs, so it runs in a container of its own, started from the base
# image and thrown away afterwards. The builder keeps nothing of it
# but the new directory under hooks/, and checks that before it
# reaches a bundle.
#
# Environment: PREK_HOME.

set -euo pipefail

mkdir build
cd build
git init --quiet .
cat > .pre-commit-config.yaml
exec prek prepare-hooks
