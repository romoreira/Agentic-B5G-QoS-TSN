// SPDX-License-Identifier: Apache-2.0
// Copyright 2026 TAS-UPF Authors
//
// TAS-UPF probe format and a dependency-free parser.
//
// A probe is an IPv4/UDP packet whose UDP payload starts with this 16-byte
// header (all multi-byte fields big-endian):
//
//   off  size  field
//   0    4     magic      = 0x54534E50 ("TSNP")
//   4    1     version    = 1
//   5    1     qfi_hint   (QFI the generator intended; informational only)
//   6    2     reserved   = 0
//   8    4     run_tag    (constant for one run; rejects stale packets)
//   12   4     probe_id   (unique per packet within a run)
//
// The same parser accepts the GTP-U encapsulated N3 form
//   Ethernet [VLAN] / IPv4 / UDP:2152 / GTPv1-U [ext hdrs] / IPv4 / UDP / probe
// and the decapsulated N6 form
//   Ethernet [VLAN] / IPv4 / UDP / probe
// so the identical definition is used by the generator, TasQueue and the
// offline joiner. The parser never writes to the buffer.

#ifndef BESS_MODULES_TAS_PROBE_H_
#define BESS_MODULES_TAS_PROBE_H_

#include <cstddef>
#include <cstdint>

namespace tas_probe {

constexpr uint32_t kMagic = 0x54534E50u;  // "TSNP"
constexpr uint8_t kVersion = 1;
constexpr size_t kHeaderBytes = 16;
constexpr uint16_t kGtpuPort = 2152;

struct ProbeInfo {
  uint32_t run_tag = 0;
  uint32_t probe_id = 0;
  uint8_t qfi_hint = 0;
  bool encapsulated = false;  // true if found inside GTP-U
};

namespace detail {

inline uint16_t Be16(const uint8_t *p) {
  return static_cast<uint16_t>((p[0] << 8) | p[1]);
}

inline uint32_t Be32(const uint8_t *p) {
  return (static_cast<uint32_t>(p[0]) << 24) |
         (static_cast<uint32_t>(p[1]) << 16) |
         (static_cast<uint32_t>(p[2]) << 8) | static_cast<uint32_t>(p[3]);
}

// Parses IPv4 at buf[off]. On success sets *udp_off to the UDP header offset
// and *udp_end to the end of the UDP datagram (bounded by len).
inline bool ParseIpv4Udp(const uint8_t *buf, size_t len, size_t off,
                         size_t *udp_off, size_t *udp_end) {
  if (off + 20 > len) return false;
  const uint8_t vihl = buf[off];
  if ((vihl >> 4) != 4) return false;
  const size_t ihl = static_cast<size_t>(vihl & 0x0f) * 4;
  if (ihl < 20 || off + ihl + 8 > len) return false;
  // Not the first fragment, or more fragments follow: no complete payload.
  if ((Be16(buf + off + 6) & 0x3fff) != 0) return false;
  if (buf[off + 9] != 17) return false;  // UDP
  size_t ip_end = off + Be16(buf + off + 2);
  if (ip_end > len) ip_end = len;  // tolerate truncated captures (snaplen)
  const size_t u = off + ihl;
  if (u + 8 > ip_end) return false;
  size_t u_end = u + Be16(buf + u + 4);
  if (u_end > ip_end) u_end = ip_end;
  if (u_end < u + 8) return false;
  *udp_off = u;
  *udp_end = u_end;
  return true;
}

// Returns the offset of the inner IPv4 header after a GTPv1-U header at off,
// or 0 on failure.
inline size_t SkipGtpu(const uint8_t *buf, size_t end, size_t off) {
  if (off + 8 > end) return 0;
  const uint8_t flags = buf[off];
  if ((flags >> 5) != 1) return 0;     // GTP version 1
  if ((flags & 0x10) == 0) return 0;   // PT = GTP (not GTP')
  if (buf[off + 1] != 0xff) return 0;  // G-PDU
  size_t p = off + 8;
  if (flags & 0x07) {  // E, S or PN present: 4 optional bytes
    if (p + 4 > end) return 0;
    uint8_t next = buf[p + 3];
    p += 4;
    if (flags & 0x04) {
      // Extension header chain: [len in 4-octet units][...][next type]
      int guard = 0;
      while (next != 0) {
        if (++guard > 16 || p + 1 > end) return 0;
        const size_t ext_len = static_cast<size_t>(buf[p]) * 4;
        if (ext_len == 0 || p + ext_len > end) return 0;
        next = buf[p + ext_len - 1];
        p += ext_len;
      }
    }
  }
  return p;
}

}  // namespace detail

// Parses an Ethernet frame. Returns true only for a valid probe header.
inline bool ParseFrame(const uint8_t *buf, size_t len, ProbeInfo *out) {
  using detail::Be16;
  using detail::Be32;
  if (!buf || !out || len < 14) return false;

  size_t off = 12;
  uint16_t ethertype = Be16(buf + off);
  for (int tags = 0;
       (ethertype == 0x8100 || ethertype == 0x88a8) && tags < 2; tags++) {
    off += 4;
    if (off + 2 > len) return false;
    ethertype = Be16(buf + off);
  }
  if (ethertype != 0x0800) return false;
  off += 2;

  size_t u = 0, u_end = 0;
  if (!detail::ParseIpv4Udp(buf, len, off, &u, &u_end)) return false;

  bool encapsulated = false;
  if (Be16(buf + u + 2) == kGtpuPort) {
    const size_t inner = detail::SkipGtpu(buf, u_end, u + 8);
    if (inner == 0) return false;
    if (!detail::ParseIpv4Udp(buf, u_end, inner, &u, &u_end)) return false;
    encapsulated = true;
  }

  const size_t p = u + 8;
  if (p + kHeaderBytes > u_end) return false;
  if (Be32(buf + p) != kMagic) return false;
  if (buf[p + 4] != kVersion) return false;

  out->qfi_hint = buf[p + 5];
  out->run_tag = Be32(buf + p + 8);
  out->probe_id = Be32(buf + p + 12);
  out->encapsulated = encapsulated;
  return true;
}

}  // namespace tas_probe

#endif  // BESS_MODULES_TAS_PROBE_H_
