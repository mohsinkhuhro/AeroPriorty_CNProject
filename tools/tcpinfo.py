"""Linux TCP_INFO reader (struct tcp_info, include/uapi/linux/tcp.h)."""
from __future__ import annotations

import socket
import struct

_FMT = "<8B24I4Q2I4IQ3Q2I2Q2I"
_SIZE = struct.calcsize(_FMT)
_NAMES = ("state ca_state retransmits probes backoff options wscale app_limited "
          "rto_us ato_us snd_mss rcv_mss unacked sacked lost retrans fackets last_data_sent_ms "
          "last_ack_sent_ms last_data_recv_ms last_ack_recv_ms pmtu rcv_ssthresh rtt_us rttvar_us "
          "snd_ssthresh snd_cwnd advmss reordering rcv_rtt_us rcv_space total_retrans "
          "pacing_rate max_pacing_rate bytes_acked bytes_received segs_out segs_in "
          "notsent_bytes min_rtt_us data_segs_in data_segs_out delivery_rate busy_time_us "
          "rwnd_limited_us sndbuf_limited_us delivered delivered_ce bytes_sent bytes_retrans "
          "dsack_dups reord_seen").split()


def tcp_info(sock: socket.socket) -> dict:
    raw = sock.getsockopt(socket.IPPROTO_TCP, socket.TCP_INFO, 256)
    if len(raw) < _SIZE:
        raw = raw + b"\x00" * (_SIZE - len(raw))
    return dict(zip(_NAMES, struct.unpack_from(_FMT, raw)))
