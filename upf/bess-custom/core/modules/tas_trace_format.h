// SPDX-License-Identifier: Apache-2.0
// Copyright 2026 TAS-UPF Authors
//
// Binary layout of the TasQueue per-packet trace dump (little-endian host).
// Dependency-free so the same definition is used by bessd and by tests.
// The Python decoder (campaigns/B/probe_trace/probe_trace_lib.py) mirrors it.

#ifndef BESS_MODULES_TAS_TRACE_FORMAT_H_
#define BESS_MODULES_TAS_TRACE_FORMAT_H_

#include <cstdint>

namespace tas_trace {

// One record per packet at its terminal TasQueue outcome.
enum Event : uint8_t {
  kEventUnwritten = 0,       // slot claimed but never filled (must stay 0)
  kEventReleased = 1,        // dequeued and handed downstream
  kEventReleasedLate = 2,    // dequeued with hold > max_hold (LATE_RELEASE)
  kEventPassthrough = 3,     // PASSTHROUGH mode, never queued
  kEventDropLate = 4,        // hold > max_hold with LATE_DROP
  kEventDropQueueFull = 5,   // class queue at its logical limit / ring full
  kEventDropUnknownClass = 6,  // no class mapping or class disabled
  kEventDropNoSchedule = 7,  // schedule not initialised
};

enum Flags : uint8_t {
  kFlagProbeValid = 1u << 0,   // probe header parsed; probe_id/run_tag valid
  kFlagEncapsulated = 1u << 1, // probe found inside GTP-U at TasQueue
  kFlagQValid = 1u << 2,       // q_ns came from a valid enqueue timestamp
};

struct Record {
  // CLOCK_REALTIME at TasQueue arrival (ProcessBatch, read once per batch).
  uint64_t q_ns;
  // CLOCK_REALTIME of the RunTask dequeue decision (read once per RunTask
  // call; shared by the burst) for released/late-dropped packets.
  // Equals q_ns for PASSTHROUGH. Zero for drops before enqueue.
  uint64_t r_ns;
  uint32_t probe_id;
  uint32_t run_tag;
  uint32_t q_phase_ns;  // PhaseNs(q_ns); includes schedule phase_offset_ns
  uint32_t r_phase_ns;  // PhaseNs(r_ns); 0 when r_ns == 0
  uint32_t schedule_generation;  // low 32 bits
  uint16_t wire_len;    // pkt->total_len() at TasQueue
  uint8_t class_value;  // value of the classification attribute (QFI)
  int8_t class_index;   // internal class, -1 if none
  uint8_t event;        // Event
  uint8_t mode;         // bess::pb::TasMode at the time of the event
  uint8_t flags;        // Flags
  uint8_t burst_pos;    // index within the RunTask burst (0 otherwise)
  uint32_t reserved;
};
static_assert(sizeof(Record) == 48, "tas_trace::Record layout changed");

struct FileHeader {
  char magic[8];  // "TASTRC01"
  uint32_t version;       // 1
  uint32_t record_bytes;  // sizeof(Record)
  uint64_t capacity;
  uint64_t recorded;      // records that follow the header
  uint64_t overflow;      // events not recorded because the buffer was full
  uint64_t untagged_skipped;  // non-probe packets not recorded
  uint64_t start_realtime_ns;
  uint64_t stop_realtime_ns;
  uint64_t dump_realtime_ns;
  uint64_t hyperperiod_ns;
  int64_t phase_offset_ns;
  uint64_t slot_ns;
  uint32_t mode_at_dump;
  uint32_t trace_untagged;  // 1 if non-probe packets were recorded
  uint64_t unwritten;       // claimed slots with event == kEventUnwritten
  uint64_t reserved[2];
};
static_assert(sizeof(FileHeader) == 128, "tas_trace::FileHeader changed");

constexpr char kFileMagic[8] = {'T', 'A', 'S', 'T', 'R', 'C', '0', '1'};
constexpr uint32_t kFileVersion = 1;

}  // namespace tas_trace

#endif  // BESS_MODULES_TAS_TRACE_FORMAT_H_
