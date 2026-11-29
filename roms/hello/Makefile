# Builds the hello-world ROMs. Needs: brew install cc65 rgbds
all: nes/hello.nes gb/hello.gb

nes/hello.nes: nes/hello.s nes/nes.cfg
	ca65 nes/hello.s -o nes/hello.o
	ld65 -C nes/nes.cfg nes/hello.o -o $@

gb/hello.gb: gb/hello.asm
	rgbasm -o gb/hello.o gb/hello.asm
	rgblink -o $@ gb/hello.o
	rgbfix -v -p 0xFF -t "HELLO" $@

clean:
	rm -f nes/*.o nes/*.nes gb/*.o gb/*.gb
