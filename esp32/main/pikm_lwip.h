#pragma once

// Called by lwIP after it converts TCP ports to host order and before
// accepting a SYN. Also checks every subsequent data packet.
err_t pikm_tcp_input(u16_t port);
#define LWIP_HOOK_TCP_INPACKET_PCB(pcb, hdr, optlen, opt1len, opt2, payload) \
    pikm_tcp_input((hdr)->dest)
