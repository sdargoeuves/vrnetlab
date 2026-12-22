VENDOR=Barracuda
NAME=CGFW
IMAGE_FORMAT=qcow2
IMAGE_GLOB=barracuda_ngfw-*.qcow2

# prepared image (see README.md), e.g. barracuda_ngfw-10.0.1-0153.qcow2 -> 10.0.1-0153
VERSION=$(shell echo $(IMAGE) | sed -e 's/barracuda_ngfw-\(.*\)\.qcow2/\1/')

-include ../../makefile-sanity.include
-include ../../makefile.include
