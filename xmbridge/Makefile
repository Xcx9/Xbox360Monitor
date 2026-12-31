# The repository paths should not contain spaces.
XSDK ?= $(HOME)/xsdk
TOOLCHAIN ?= $(HOME)/xsdk-gcc/bin/powerpc-xsdk-elf-
BASE ?= 0x91500000
CC = $(TOOLCHAIN)gcc
HOST_CC ?= cc
OUT = build/XMBridge
FLAGS = -std=gnu17 -Wall -Wextra -Werror -I$(XSDK)/include
TARGET_FLAGS = $(FLAGS) -mcpu=cell -O2 -fno-pic -msoft-float -mno-altivec -fno-tree-loop-distribute-patterns

.PHONY: all host-test
all:
	$(MAKE) -C "$(XSDK)" TOOLCHAIN="$(TOOLCHAIN)" build/libxsdk_plugin.a
	mkdir -p $(OUT)
	$(CC) $(TARGET_FLAGS) -c plugin.c -o build/plugin.o
	$(CC) -static -nostdlib -T $(XSDK)/src/xsdk_plugin.ld -Wl,--defsym=xsdk_plugin_base=$(BASE) \
	    -Wl,-Map,build/XMBridge.map -o build/XMBridge.elf build/plugin.o $(XSDK)/build/libxsdk_plugin.a -lgcc
	$(TOOLCHAIN)objdump -d build/XMBridge.elf > build/disassembly.txt
	python3 $(XSDK)/tools/check_plugin.py < build/disassembly.txt
	python3 $(XSDK)/tools/elf2xex.py --dll $(BASE) build/XMBridge.elf $(OUT)/XMBridge.xex
	python3 package.py $(OUT) $(BASE)

host-test:
	mkdir -p build
	$(HOST_CC) $(FLAGS) -O2 host_test.c -o build/host_test
	./build/host_test > build/reply.bin
	python3 check_frame.py build/reply.bin
