VENDOR=Microsoft
NAME=Windows
IMAGE_FORMAT=qcow2
IMAGE_GLOB=windows-server-*.qcow2

# golden image built by prepare-golden.py (see README.md), e.g.
# windows-server-2022.qcow2 -> vrnetlab/microsoft_windows:2022
VERSION=$(shell echo $(IMAGE) | sed -e 's/windows-server-\(.*\)\.qcow2/\1/')

-include ../../makefile-sanity.include
-include ../../makefile.include

# Step 1 (once): make golden   -> downloads the Evaluation ISO if needed, installs Windows
#                                 unattended into windows-server-2022.qcow2 (see README.md)
# Step 2:        make          -> docker image vrnetlab/microsoft_windows:2022
# Options for make golden: WIN_ISO=/path/to/your.iso (skip the download), WIN_LANG=fr-fr,
#                          WIN_MODE=core (no desktop, untested), WIN_VERSION=2022
WIN_MODE ?= desktop
WIN_VERSION ?= 2022
WIN_LANG ?= en-us
WIN_ISO ?= windows-server-$(WIN_VERSION)-eval.iso
GOLDEN = windows-server-$(WIN_VERSION)$(if $(filter core,$(WIN_MODE)),-core,).qcow2

.PHONY: golden iso
iso:
	./download-iso.py "$(WIN_ISO)" --version $(WIN_VERSION) --lang $(WIN_LANG)

golden: iso
	./prepare-golden.py "$(WIN_ISO)" "$(GOLDEN)" --mode $(WIN_MODE) --version $(WIN_VERSION)
