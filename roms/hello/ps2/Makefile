EE_BIN=img.elf
EE_OBJS=main.o
EE_LIBS=-lgskit -ldmakit -lc
EE_INCS+=-I$(GSKIT)/include
EE_LDFLAGS+=-L$(GSKIT)/lib
all: $(EE_BIN)
include $(PS2SDK)/samples/Makefile.pref
include $(PS2SDK)/samples/Makefile.eeglobal
