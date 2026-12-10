// SPDX-License-Identifier: Apache-2.0
// Copyright 2026 TAS-UPF Authors

#ifndef BESS_MODULES_TAS_QUEUE_H_
#define BESS_MODULES_TAS_QUEUE_H_

#include <array>
#include <atomic>
#include <cstdint>
#include <memory>
#include <string>
#include <vector>

#include "../kmod/llring.h"
#include "../module.h"
#include "../pb/module_msg.pb.h"
#include "tas_trace_format.h"

class TasQueue final : public Module {
 public:
  static const Commands cmds;

  static constexpr uint32_t kMaxClasses = 64;
  static constexpr uint32_t kQfiSpace = 256;
  static constexpr int16_t kNoClass = -1;

  TasQueue();

  CommandResponse Init(const bess::pb::TasQueueArg &arg);
  void DeInit() override;

  void ProcessBatch(Context *ctx, bess::PacketBatch *batch) override;

  struct task_result RunTask(Context *ctx, bess::PacketBatch *batch,
                             void *arg) override;

  std::string GetDesc() const override;

  CommandResponse CommandSetSchedule(
      const bess::pb::TasQueueCommandSetScheduleArg &arg);

  CommandResponse CommandSetMode(
      const bess::pb::TasQueueCommandSetModeArg &arg);

  CommandResponse CommandGetSchedule(const bess::pb::EmptyArg &arg);

  CommandResponse CommandGetStatus(const bess::pb::EmptyArg &arg);

  CommandResponse CommandResetStats(const bess::pb::EmptyArg &arg);

  // Per-packet trace (probe_id, enqueue/release times, terminal event).
  CommandResponse CommandTraceStart(
      const bess::pb::TasQueueCommandTraceStartArg &arg);
  CommandResponse CommandTraceStop(const bess::pb::EmptyArg &arg);
  CommandResponse CommandTraceStatus(const bess::pb::EmptyArg &arg);
  CommandResponse CommandTraceDump(
      const bess::pb::TasQueueCommandTraceDumpArg &arg);
  CommandResponse CommandTraceFree(const bess::pb::EmptyArg &arg);

  CheckConstraintResult CheckModuleConstraints() const override;

 private:
  struct ClassConfig {
    bool enabled = false;
    bool best_effort = false;

    uint8_t qfi = 0;
    uint32_t priority = 0;

    uint64_t window_start_ns = 0;
    uint64_t window_end_ns = 0;
    uint64_t max_hold_ns = 0;

    // Logical queue limit. Physical queue storage is allocated at Init().
    uint64_t queue_limit = 0;
  };

  struct Schedule {
    uint64_t hyperperiod_ns = 0;
    uint64_t slot_ns = 0;

    int64_t phase_offset_ns = 0;

    bess::pb::TasLatePolicy late_policy = bess::pb::TAS_LATE_DROP;
    bess::pb::TasMode mode = bess::pb::TAS_MODE_PASSTHROUGH;

    uint64_t generation = 0;
    uint32_t active_classes = 0;

    int16_t best_effort_class = kNoClass;

    // qfi_to_class[qfi] -> internal class index.
    std::array<int16_t, kQfiSpace> qfi_to_class{};

    // calendar[slot] -> internal class index.
    // kNoClass denotes an unreserved slot.
    std::vector<int16_t> calendar;

    // Used by STRICT_PRIORITY mode.
    std::vector<uint8_t> priority_order;

    std::array<ClassConfig, kMaxClasses> classes;
  };

  struct ClassRuntime {
    struct llring *queue = nullptr;
    uint64_t physical_size = 0;

    std::atomic<uint64_t> peak_occupancy{0};

    std::atomic<uint64_t> enqueued{0};
    std::atomic<uint64_t> released{0};

    std::atomic<uint64_t> dropped_full{0};
    std::atomic<uint64_t> dropped_late{0};
    std::atomic<uint64_t> released_late{0};

    std::atomic<uint64_t> hold_ns_sum{0};
    std::atomic<uint64_t> hold_ns_max{0};
  };

  int AllocateQueue(ClassRuntime *runtime, uint64_t slots);
  void FreeQueues();

  CommandResponse BuildInitialSchedule(
      const bess::pb::TasQueueArg &arg,
      uint64_t generation,
      std::shared_ptr<const Schedule> *out);

  CommandResponse BuildRuntimeSchedule(
      const bess::pb::TasQueueCommandSetScheduleArg &arg,
      uint64_t generation,
      std::shared_ptr<const Schedule> *out);

  std::shared_ptr<const Schedule> LoadSchedule() const;

  uint64_t PhaseNs(const Schedule &schedule, uint64_t now_ns) const;

  int16_t LookupPacketClass(const Schedule &schedule,
                            bess::Packet *pkt) const;

  bool EnqueuePacket(const Schedule &schedule,
                     int16_t class_index,
                     bess::Packet *pkt,
                     uint64_t now_ns);

  uint32_t DrainClass(Context *ctx,
                      bess::PacketBatch *batch,
                      const Schedule &schedule,
                      int16_t class_index,
                      uint64_t now_ns,
                      uint32_t max_packets);

  int16_t SelectQueueDrainClass(const Schedule &schedule);
  int16_t SelectStrictPriorityClass(const Schedule &schedule);
  int16_t SelectTasClass(const Schedule &schedule, uint64_t now_ns);

  void UpdatePeak(std::atomic<uint64_t> *peak, uint64_t value);
  void ResetStats();

  bool TraceOn() const {
    return trace_enabled_.load(std::memory_order_acquire);
  }

  // Records the terminal outcome of pkt. Must be called before the packet
  // is freed or handed downstream. schedule may be null.
  void TraceEvent(const Schedule *schedule, bess::Packet *pkt, uint8_t event,
                  int16_t class_index, uint64_t q_ns, uint64_t r_ns,
                  bool q_valid, uint8_t burst_pos);

  void TraceRelease();

  std::array<ClassRuntime, kMaxClasses> class_runtime_;

  // Metadata IDs.
  int class_attr_id_ = -1;
  int enqueue_ts_attr_id_ = -1;

  std::string class_attr_name_ = "qfi";

  uint64_t default_queue_size_ = 1024;
  uint32_t burst_ = bess::PacketBatch::kMaxBurst;
  bool prefetch_ = false;

  // Used only by QUEUE_DRAIN mode.
  uint32_t queue_drain_cursor_ = 0;

  // The control plane builds a complete immutable schedule and atomically
  // replaces this pointer. RunTask therefore performs no locking when reading
  // the active calendar.
  std::shared_ptr<const Schedule> schedule_;
  std::atomic<uint64_t> schedule_generation_{0};

  // Global datapath counters.
  std::atomic<uint64_t> process_calls_{0};
  std::atomic<uint64_t> task_calls_{0};

  std::atomic<uint64_t> packets_seen_{0};
  std::atomic<uint64_t> packets_enqueued_{0};

  // Current total backlog across all TAS queues.
  // RunTask remains active while packets wait for a future window
  // without scanning all classes on every invocation.
  std::atomic<uint64_t> queued_packets_{0};

  std::atomic<uint64_t> packets_released_{0};
  std::atomic<uint64_t> packets_passthrough_{0};

  std::atomic<uint64_t> unknown_class_drops_{0};
  std::atomic<uint64_t> queue_full_drops_{0};
  std::atomic<uint64_t> late_drops_{0};
  std::atomic<uint64_t> late_releases_{0};

  // Raw TSC cost counters for scheduler-overhead evaluation.
  std::atomic<uint64_t> process_cycles_{0};
  std::atomic<uint64_t> task_cycles_{0};

  std::atomic<uint64_t> max_process_cycles_{0};
  std::atomic<uint64_t> max_task_cycles_{0};

  // Per-packet trace. The buffer is (re)allocated only by trace_start, a
  // THREAD_UNSAFE command issued with workers paused. Writers claim slots
  // with fetch_add; when the buffer is full the event is counted in
  // trace_overflow_ and not recorded (no wrap-around, no silent loss).
  tas_trace::Record *trace_buf_ = nullptr;
  uint64_t trace_capacity_ = 0;
  bool trace_untagged_ = false;
  uint64_t trace_start_ns_ = 0;
  uint64_t trace_stop_ns_ = 0;

  std::atomic<bool> trace_enabled_{false};
  std::atomic<uint64_t> trace_next_{0};
  std::atomic<uint64_t> trace_overflow_{0};
  std::atomic<uint64_t> trace_untagged_skipped_{0};
};

#endif  // BESS_MODULES_TAS_QUEUE_H_
