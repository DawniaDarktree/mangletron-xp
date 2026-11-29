#include <gsKit.h>
#include <dmaKit.h>
#include <gsToolkit.h>
#include <string.h>
#include "img.h"
static unsigned char buf[128*128*4] __attribute__((aligned(64)));
int main(void){
  GSGLOBAL *g=gsKit_init_global();
  dmaKit_init(D_CTRL_RELE_OFF,D_CTRL_MFD_OFF,D_CTRL_STS_UNSPEC,D_CTRL_STD_OFF,D_CTRL_RCYC_8,1<<DMA_CHANNEL_GIF);
  dmaKit_chan_init(DMA_CHANNEL_GIF);
  gsKit_init_screen(g);
  gsKit_mode_switch(g,GS_ONESHOT);
  memcpy(buf,img,sizeof buf);
  GSTEXTURE t; memset(&t,0,sizeof t);
  t.Width=128;t.Height=128;t.PSM=GS_PSM_CT32;t.Mem=(void*)buf;t.Filter=GS_FILTER_NEAREST;
  t.Vram=gsKit_vram_alloc(g,gsKit_texture_size(128,128,GS_PSM_CT32),GSKIT_ALLOC_USERBUFFER);
  gsKit_texture_upload(g,&t);
  for(;;){
    gsKit_clear(g,GS_SETREG_RGBAQ(0x20,0x20,0x40,0x00,0x00));
    gsKit_prim_sprite_texture(g,&t,40,20,0,0,40+560,20+410,128,128,1,GS_SETREG_RGBAQ(0x80,0x80,0x80,0x80,0x00));
    gsKit_sync_flip(g);
    gsKit_queue_exec(g);
  }
}
