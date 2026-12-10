// SPDX-License-Identifier: Apache-2.0
// Copyright 2026 TAS-UPF Authors

#include "tas_queue.h"

#include <algorithm>
#include <cerrno>
#include <cstdio>
#include <cstdlib>
#include <cstring>
#include <limits>
#include <memory>
#include <time.h>
#include <sstream>
#include <utility>

#include "../utils/time.h"
#include "tas_probe.h"

namespace {

constexpr uint64_t kDefaultQueueSize = 1024;
constexpr uint64_t kMinQueueSize = 4;
constexpr uint64_t kMaxQueueSize = 16384;

// Protect the control plane from accidentally constructing an excessively
// large calendar. 1,048,576 slots is already far beyond the expected TAS-UPF
// experimental configurations.
constexpr uint64_t kMaxCalendarSlots = 1ULL << 20;

constexpr int kPacketOverheadBytes = 24;

// Per-packet trace capacity bounds (records of 48 bytes).
constexpr uint64_t kDefaultTraceCapacity = 1ULL << 20;  // 48 MiB
constexpr uint64_t kMaxTraceCapacity = 1ULL << 23;      // 384 MiB

uint64_t RealtimeNs() {
  struct timespec ts;
  clock_gettime(CLOCK_REALTIME, &ts);
  return static_cast<uint64_t>(ts.tv_sec) * 1000000000ULL +
         static_cast<uint64_t>(ts.tv_nsec);
}

bool ValidMode(bess::pb::TasMode mode) {
  switch (mode) {
    case bess::pb::TAS_MODE_PASSTHROUGH:
    case bess::pb::TAS_MODE_QUEUE_DRAIN:
    case bess::pb::TAS_MODE_STRICT_PRIORITY:
    case bess::pb::TAS_MODE_TAS:
      return true;
    default:
      return false;
  }
}

bool ValidLatePolicy(bess::pb::TasLatePolicy policy) {
  switch (policy) {
    case bess::pb::TAS_LATE_DROP:
    case bess::pb::TAS_LATE_RELEASE:
      return true;
    default:
      return false;
  }
}

}  // namespace

const Commands TasQueue::cmds = {
    {"set_schedule", "TasQueueCommandSetScheduleArg",
     MODULE_CMD_FUNC(&TasQueue::CommandSetSchedule), Command::THREAD_UNSAFE},

    {"set_mode", "TasQueueCommandSetModeArg",
     MODULE_CMD_FUNC(&TasQueue::CommandSetMode), Command::THREAD_UNSAFE},

    {"get_schedule", "EmptyArg",
     MODULE_CMD_FUNC(&TasQueue::CommandGetSchedule), Command::THREAD_SAFE},

    {"get_status", "EmptyArg",
     MODULE_CMD_FUNC(&TasQueue::CommandGetStatus), Command::THREAD_SAFE},

    {"reset_stats", "EmptyArg",
     MODULE_CMD_FUNC(&TasQueue::CommandResetStats), Command::THREAD_UNSAFE},

    {"trace_start", "TasQueueCommandTraceStartArg",
     MODULE_CMD_FUNC(&TasQueue::CommandTraceStart), Command::THREAD_UNSAFE},

    {"trace_stop", "EmptyArg",
     MODULE_CMD_FUNC(&TasQueue::CommandTraceStop), Command::THREAD_UNSAFE},

    {"trace_status", "EmptyArg",
     MODULE_CMD_FUNC(&TasQueue::CommandTraceStatus), Command::THREAD_SAFE},

    {"trace_dump", "TasQueueCommandTraceDumpArg",
     MODULE_CMD_FUNC(&TasQueue::CommandTraceDump), Command::THREAD_UNSAFE},

    {"trace_free", "EmptyArg",
     MODULE_CMD_FUNC(&TasQueue::CommandTraceFree), Command::THREAD_UNSAFE},
};

TasQueue::TasQueue() : Module() {
  is_task_ = true;
  propagate_workers_ = false;

  // The enqueue side may be reached by multiple workers.
  // RunTask remains a single consumer.
  max_allowed_workers_ = Worker::kMaxWorkers;
}

int TasQueue::AllocateQueue(ClassRuntime *runtime, uint64_t slots) {
  if (!runtime) {
    return -EINVAL;
  }

  if (slots < kMinQueueSize || slots > kMaxQueueSize) {
    return -EINVAL;
  }

  if (slots & (slots - 1)) {
    return -EINVAL;
  }

  const int bytes =
      llring_bytes_with_slots(static_cast<unsigned int>(slots));

  auto *queue = reinterpret_cast<llring *>(
      std::aligned_alloc(alignof(llring), bytes));

  if (!queue) {
    return -ENOMEM;
  }

  const int ret =
      llring_init(queue, static_cast<unsigned int>(slots), 0, 1);

  if (ret != 0) {
    std::free(queue);
    return -EINVAL;
  }

  runtime->queue = queue;
  runtime->physical_size = slots;

  return 0;
}

void TasQueue::FreeQueues() {
  for (auto &runtime : class_runtime_) {
    if (!runtime.queue) {
      continue;
    }

    bess::Packet *pkt = nullptr;

    while (llring_sc_dequeue(runtime.queue,
                            reinterpret_cast<void **>(&pkt)) == 0) {
      bess::Packet::Free(pkt);
    }

    std::free(runtime.queue);
    runtime.queue = nullptr;
    runtime.physical_size = 0;
  }

  queued_packets_.store(0, std::memory_order_relaxed);
}

CommandResponse TasQueue::BuildInitialSchedule(
    const bess::pb::TasQueueArg &arg,
    uint64_t generation,
    std::shared_ptr<const Schedule> *out) {
  if (!out) {
    return CommandFailure(EINVAL, "invalid schedule output pointer");
  }

  if (!ValidMode(arg.mode())) {
    return CommandFailure(EINVAL, "invalid TAS mode");
  }

  if (!ValidLatePolicy(arg.late_policy())) {
    return CommandFailure(EINVAL, "invalid late policy");
  }

  if (arg.hyperperiod_ns() == 0) {
    return CommandFailure(EINVAL, "hyperperiod_ns must be greater than zero");
  }

  if (arg.hyperperiod_ns() >
      static_cast<uint64_t>(std::numeric_limits<int64_t>::max())) {
    return CommandFailure(EINVAL, "hyperperiod_ns is too large");
  }

  if (arg.slot_ns() == 0) {
    return CommandFailure(EINVAL, "slot_ns must be greater than zero");
  }

  if (arg.hyperperiod_ns() % arg.slot_ns() != 0) {
    return CommandFailure(
        EINVAL, "hyperperiod_ns must be divisible by slot_ns");
  }

  const uint64_t slot_count = arg.hyperperiod_ns() / arg.slot_ns();

  if (slot_count == 0 || slot_count > kMaxCalendarSlots) {
    return CommandFailure(
        EINVAL, "calendar must contain between 1 and %llu slots",
        static_cast<unsigned long long>(kMaxCalendarSlots));
  }

  if (arg.classes_size() >
      static_cast<int>(kMaxClasses)) {
    return CommandFailure(EINVAL, "at most %u classes are supported",
                          kMaxClasses);
  }

  auto schedule = std::make_shared<Schedule>();

  schedule->hyperperiod_ns = arg.hyperperiod_ns();
  schedule->slot_ns = arg.slot_ns();
  schedule->phase_offset_ns = arg.phase_offset_ns();
  schedule->late_policy = arg.late_policy();
  schedule->mode = arg.mode();
  schedule->generation = generation;

  schedule->qfi_to_class.fill(kNoClass);
  schedule->calendar.assign(slot_count, kNoClass);

  std::array<bool, kMaxClasses> class_seen{};
  std::array<bool, kQfiSpace> qfi_seen{};

  for (const auto &cfg : arg.classes()) {
    if (cfg.class_id() >= kMaxClasses) {
      return CommandFailure(EINVAL,
                            "class_id %u exceeds maximum class_id %u",
                            cfg.class_id(), kMaxClasses - 1);
    }

    if (cfg.qfi() >= kQfiSpace) {
      return CommandFailure(EINVAL,
                            "classification value %u exceeds one-byte range",
                            cfg.qfi());
    }

    const uint32_t class_id = cfg.class_id();

    if (class_seen[class_id]) {
      return CommandFailure(EINVAL, "duplicate class_id %u", class_id);
    }

    class_seen[class_id] = true;

    ClassConfig &dst = schedule->classes[class_id];

    dst.enabled = cfg.enabled();
    dst.best_effort = cfg.best_effort();
    dst.qfi = static_cast<uint8_t>(cfg.qfi());
    dst.priority = cfg.priority();
    dst.window_start_ns = cfg.window_start_ns();
    dst.window_end_ns = cfg.window_end_ns();
    dst.max_hold_ns = cfg.max_hold_ns();

    const uint64_t requested_queue_size =
        cfg.queue_size() == 0 ? default_queue_size_ : cfg.queue_size();

    if (requested_queue_size < kMinQueueSize ||
        requested_queue_size > default_queue_size_) {
      return CommandFailure(
          EINVAL,
          "class %u queue_size must be in [%llu, %llu]; "
          "default_queue_size is the preallocated physical limit",
          class_id,
          static_cast<unsigned long long>(kMinQueueSize),
          static_cast<unsigned long long>(default_queue_size_));
    }

    dst.queue_limit = requested_queue_size;

    if (!dst.enabled) {
      continue;
    }

    if (qfi_seen[dst.qfi]) {
      return CommandFailure(
          EINVAL, "classification value/QFI %u is mapped more than once",
          static_cast<unsigned int>(dst.qfi));
    }

    qfi_seen[dst.qfi] = true;
    schedule->qfi_to_class[dst.qfi] =
        static_cast<int16_t>(class_id);

    schedule->active_classes++;

    if (dst.best_effort) {
      if (schedule->best_effort_class != kNoClass) {
        return CommandFailure(
            EINVAL, "only one best-effort class may be configured");
      }

      schedule->best_effort_class =
          static_cast<int16_t>(class_id);
    } else {
      if (dst.window_start_ns >= dst.window_end_ns) {
        return CommandFailure(
            EINVAL, "class %u has invalid window [%llu,%llu)",
            class_id,
            static_cast<unsigned long long>(dst.window_start_ns),
            static_cast<unsigned long long>(dst.window_end_ns));
      }

      if (dst.window_end_ns > schedule->hyperperiod_ns) {
        return CommandFailure(
            EINVAL, "class %u window exceeds the hyperperiod", class_id);
      }

      if ((dst.window_start_ns % schedule->slot_ns) != 0 ||
          (dst.window_end_ns % schedule->slot_ns) != 0) {
        return CommandFailure(
            EINVAL,
            "class %u window boundaries must align with slot_ns",
            class_id);
      }

      const uint64_t first_slot =
          dst.window_start_ns / schedule->slot_ns;

      const uint64_t last_slot =
          dst.window_end_ns / schedule->slot_ns;

      for (uint64_t slot = first_slot; slot < last_slot; slot++) {
        if (schedule->calendar[slot] != kNoClass) {
          return CommandFailure(
              EINVAL,
              "class %u overlaps class %d at calendar slot %llu",
              class_id,
              static_cast<int>(schedule->calendar[slot]),
              static_cast<unsigned long long>(slot));
        }

        schedule->calendar[slot] =
            static_cast<int16_t>(class_id);
      }
    }

    schedule->priority_order.push_back(
        static_cast<uint8_t>(class_id));
  }

  if (schedule->mode != bess::pb::TAS_MODE_PASSTHROUGH &&
      schedule->active_classes == 0) {
    return CommandFailure(
        EINVAL, "at least one enabled class is required in this mode");
  }

  std::sort(
      schedule->priority_order.begin(),
      schedule->priority_order.end(),
      [&schedule](uint8_t lhs, uint8_t rhs) {
        const ClassConfig &a = schedule->classes[lhs];
        const ClassConfig &b = schedule->classes[rhs];

        if (a.priority != b.priority) {
          return a.priority < b.priority;
        }

        return lhs < rhs;
      });

  *out = schedule;
  return CommandSuccess();
}

CommandResponse TasQueue::BuildRuntimeSchedule(
    const bess::pb::TasQueueCommandSetScheduleArg &arg,
    uint64_t generation,
    std::shared_ptr<const Schedule> *out) {
  const auto current = LoadSchedule();

  if (!current) {
    return CommandFailure(EINVAL, "TAS schedule is not initialized");
  }

  bess::pb::TasQueueArg replacement;

  replacement.set_hyperperiod_ns(arg.hyperperiod_ns());
  replacement.set_slot_ns(arg.slot_ns());
  replacement.set_default_queue_size(default_queue_size_);
  replacement.set_burst(burst_);
  replacement.set_class_attr(class_attr_name_);
  replacement.set_mode(current->mode);
  replacement.set_late_policy(arg.late_policy());
  replacement.set_phase_offset_ns(arg.phase_offset_ns());
  replacement.set_prefetch(prefetch_);

  for (const auto &cfg : arg.classes()) {
    *replacement.add_classes() = cfg;
  }

  return BuildInitialSchedule(replacement, generation, out);
}

CommandResponse TasQueue::Init(const bess::pb::TasQueueArg &arg) {
  default_queue_size_ =
      arg.default_queue_size() == 0
          ? kDefaultQueueSize
          : arg.default_queue_size();

  if (default_queue_size_ < kMinQueueSize ||
      default_queue_size_ > kMaxQueueSize) {
    return CommandFailure(
        EINVAL, "default_queue_size must be in [%llu,%llu]",
        static_cast<unsigned long long>(kMinQueueSize),
        static_cast<unsigned long long>(kMaxQueueSize));
  }

  if (default_queue_size_ & (default_queue_size_ - 1)) {
    return CommandFailure(
        EINVAL, "default_queue_size must be a power of two");
  }

  burst_ =
      arg.burst() == 0
          ? bess::PacketBatch::kMaxBurst
          : arg.burst();

  if (burst_ > bess::PacketBatch::kMaxBurst) {
    return CommandFailure(
        EINVAL, "burst must be in [1,%zu]",
        bess::PacketBatch::kMaxBurst);
  }

  prefetch_ = arg.prefetch();

  class_attr_name_ =
      arg.class_attr().empty() ? "qfi" : arg.class_attr();

  std::shared_ptr<const Schedule> initial_schedule;

  CommandResponse err =
      BuildInitialSchedule(arg, 1, &initial_schedule);

  if (err.error().code() != 0) {
    return err;
  }

  using AccessMode =
      bess::metadata::Attribute::AccessMode;

  class_attr_id_ =
      AddMetadataAttr(class_attr_name_,
                      sizeof(uint8_t),
                      AccessMode::kRead);

  if (class_attr_id_ < 0) {
    return CommandFailure(
        -class_attr_id_,
        "failed to register classification metadata '%s'",
        class_attr_name_.c_str());
  }

  // Written by Timestamp(attr_name='tas_enqueue_ns') immediately upstream.
  enqueue_ts_attr_id_ =
      AddMetadataAttr("tas_enqueue_ns",
                      sizeof(uint64_t),
                      AccessMode::kUpdate);

  if (enqueue_ts_attr_id_ < 0) {
    return CommandFailure(
        -enqueue_ts_attr_id_,
        "failed to register tas_enqueue_ns metadata");
  }

  const task_id_t tid = RegisterTask(nullptr);

  if (tid == INVALID_TASK_ID) {
    return CommandFailure(ENOMEM, "TAS task creation failed");
  }

  // Preallocate every class queue once. Runtime schedule changes therefore
  // never allocate queue memory in the datapath.
  for (uint32_t i = 0; i < kMaxClasses; i++) {
    const int ret =
        AllocateQueue(&class_runtime_[i],
                      default_queue_size_);

    if (ret != 0) {
      FreeQueues();
      return CommandFailure(
          -ret, "failed to allocate queue for class %u", i);
    }
  }

  schedule_generation_.store(1, std::memory_order_relaxed);

  std::atomic_store_explicit(
      &schedule_,
      initial_schedule,
      std::memory_order_release);

  ResetStats();

  return CommandSuccess();
}

void TasQueue::DeInit() {
  FreeQueues();
  TraceRelease();

  std::shared_ptr<const Schedule> empty;
  std::atomic_store_explicit(
      &schedule_, empty, std::memory_order_release);
}

std::shared_ptr<const TasQueue::Schedule>
TasQueue::LoadSchedule() const {
  return std::atomic_load_explicit(
      &schedule_, std::memory_order_acquire);
}

uint64_t TasQueue::PhaseNs(
    const Schedule &schedule,
    uint64_t now_ns) const {
  const uint64_t hyperperiod =
      schedule.hyperperiod_ns;

  uint64_t phase = now_ns % hyperperiod;

  int64_t offset =
      schedule.phase_offset_ns %
      static_cast<int64_t>(hyperperiod);

  if (offset >= 0) {
    phase += static_cast<uint64_t>(offset);

    if (phase >= hyperperiod) {
      phase -= hyperperiod;
    }

    return phase;
  }

  const uint64_t negative =
      static_cast<uint64_t>(-offset);

  if (phase >= negative) {
    return phase - negative;
  }

  return hyperperiod - (negative - phase);
}

int16_t TasQueue::LookupPacketClass(
    const Schedule &schedule,
    bess::Packet *pkt) const {
  const auto offset =
      attr_offset(class_attr_id_);

  if (offset < 0) {
    return kNoClass;
  }

  const uint8_t class_value =
      get_attr_with_offset<uint8_t>(offset, pkt);

  return schedule.qfi_to_class[class_value];
}

void TasQueue::UpdatePeak(
    std::atomic<uint64_t> *peak,
    uint64_t value) {
  uint64_t current =
      peak->load(std::memory_order_relaxed);

  while (value > current &&
         !peak->compare_exchange_weak(
             current,
             value,
             std::memory_order_relaxed,
             std::memory_order_relaxed)) {
  }
}

bool TasQueue::EnqueuePacket(
    const Schedule &schedule,
    int16_t class_index,
    bess::Packet *pkt,
    uint64_t now_ns) {
  const auto timestamp_offset = attr_offset(enqueue_ts_attr_id_);
  if (timestamp_offset >= 0) {
    set_attr_with_offset<uint64_t>(timestamp_offset, pkt, now_ns);
  }

  if (class_index < 0 ||
      class_index >= static_cast<int16_t>(kMaxClasses)) {
    unknown_class_drops_.fetch_add(
        1, std::memory_order_relaxed);

    if (TraceOn()) {
      TraceEvent(&schedule, pkt, tas_trace::kEventDropUnknownClass,
                 class_index, now_ns, 0, true, 0);
    }

    bess::Packet::Free(pkt);
    return false;
  }

  const ClassConfig &cfg =
      schedule.classes[class_index];

  if (!cfg.enabled) {
    unknown_class_drops_.fetch_add(
        1, std::memory_order_relaxed);

    if (TraceOn()) {
      TraceEvent(&schedule, pkt, tas_trace::kEventDropUnknownClass,
                 class_index, now_ns, 0, true, 0);
    }

    bess::Packet::Free(pkt);
    return false;
  }

  ClassRuntime &runtime =
      class_runtime_[class_index];

  if (!runtime.queue) {
    queue_full_drops_.fetch_add(
        1, std::memory_order_relaxed);

    runtime.dropped_full.fetch_add(
        1, std::memory_order_relaxed);

    if (TraceOn()) {
      TraceEvent(&schedule, pkt, tas_trace::kEventDropQueueFull,
                 class_index, now_ns, 0, true, 0);
    }

    bess::Packet::Free(pkt);
    return false;
  }

  // llring reserves one slot internally. Keep the logical limit consistent
  // with the BESS Queue module's ring semantics.
  const uint64_t count =
      llring_count(runtime.queue);

  if (cfg.queue_limit <= 1 ||
      count >= cfg.queue_limit - 1) {
    queue_full_drops_.fetch_add(
        1, std::memory_order_relaxed);

    runtime.dropped_full.fetch_add(
        1, std::memory_order_relaxed);

    if (TraceOn()) {
      TraceEvent(&schedule, pkt, tas_trace::kEventDropQueueFull,
                 class_index, now_ns, 0, true, 0);
    }

    bess::Packet::Free(pkt);
    return false;
  }

  // Increment first so the consumer can never dequeue an item before the
  // global backlog counter reflects its existence.
  queued_packets_.fetch_add(
      1, std::memory_order_relaxed);

  const int ret =
      llring_mp_enqueue(runtime.queue, pkt);

  if (ret != 0) {
    queued_packets_.fetch_sub(
        1, std::memory_order_relaxed);

    queue_full_drops_.fetch_add(
        1, std::memory_order_relaxed);

    runtime.dropped_full.fetch_add(
        1, std::memory_order_relaxed);

    if (TraceOn()) {
      TraceEvent(&schedule, pkt, tas_trace::kEventDropQueueFull,
                 class_index, now_ns, 0, true, 0);
    }

    bess::Packet::Free(pkt);
    return false;
  }

  runtime.enqueued.fetch_add(
      1, std::memory_order_relaxed);

  packets_enqueued_.fetch_add(
      1, std::memory_order_relaxed);

  UpdatePeak(
      &runtime.peak_occupancy,
      llring_count(runtime.queue));

  return true;
}

void TasQueue::ProcessBatch(
    Context *ctx,
    bess::PacketBatch *batch) {
  const uint64_t cycle_start = rdtsc();

  process_calls_.fetch_add(
      1, std::memory_order_relaxed);

  const uint32_t count = batch->cnt();

  packets_seen_.fetch_add(
      count, std::memory_order_relaxed);

  const auto schedule = LoadSchedule();
  const bool trace_on = TraceOn();

  if (!schedule) {
    if (trace_on) {
      const uint64_t t = RealtimeNs();
      for (uint32_t i = 0; i < count; i++) {
        TraceEvent(nullptr, batch->pkts()[i],
                   tas_trace::kEventDropNoSchedule, kNoClass, t, 0, true, 0);
      }
    }

    bess::Packet::Free(batch->pkts(), count);

    unknown_class_drops_.fetch_add(
        count, std::memory_order_relaxed);

    const uint64_t elapsed =
        rdtsc() - cycle_start;

    process_cycles_.fetch_add(
        elapsed, std::memory_order_relaxed);

    UpdatePeak(&max_process_cycles_, elapsed);
    return;
  }

  if (schedule->mode ==
      bess::pb::TAS_MODE_PASSTHROUGH) {
    packets_passthrough_.fetch_add(
        count, std::memory_order_relaxed);

    if (trace_on) {
      // A passthrough packet is never queued: q_ns == r_ns == arrival time.
      const uint64_t t = RealtimeNs();
      for (uint32_t i = 0; i < count; i++) {
        bess::Packet *pkt = batch->pkts()[i];
        TraceEvent(schedule.get(), pkt, tas_trace::kEventPassthrough,
                   LookupPacketClass(*schedule, pkt), t, t, true, 0);
      }
    }

    // Stop the local cycle measurement before invoking downstream modules.
    const uint64_t elapsed =
        rdtsc() - cycle_start;

    process_cycles_.fetch_add(
        elapsed, std::memory_order_relaxed);

    UpdatePeak(&max_process_cycles_, elapsed);

    RunNextModule(ctx, batch);
    return;
  }

  const auto class_offset =
      attr_offset(class_attr_id_);

  if (class_offset < 0) {
    if (trace_on) {
      const uint64_t t = RealtimeNs();
      for (uint32_t i = 0; i < count; i++) {
        TraceEvent(schedule.get(), batch->pkts()[i],
                   tas_trace::kEventDropUnknownClass, kNoClass, t, 0, true,
                   0);
      }
    }

    bess::Packet::Free(batch->pkts(), count);

    unknown_class_drops_.fetch_add(
        count, std::memory_order_relaxed);

    const uint64_t elapsed =
        rdtsc() - cycle_start;

    process_cycles_.fetch_add(
        elapsed, std::memory_order_relaxed);

    UpdatePeak(&max_process_cycles_, elapsed);
    return;
  }

  struct timespec wall_time;
  clock_gettime(CLOCK_REALTIME, &wall_time);
  const uint64_t now_ns =
      static_cast<uint64_t>(wall_time.tv_sec) * 1000000000ULL +
      static_cast<uint64_t>(wall_time.tv_nsec);

  for (uint32_t i = 0; i < count; i++) {
    bess::Packet *pkt =
        batch->pkts()[i];

    const int16_t class_index =
        LookupPacketClass(*schedule, pkt);

    if (class_index == kNoClass) {
      unknown_class_drops_.fetch_add(
          1, std::memory_order_relaxed);

      if (trace_on) {
        TraceEvent(schedule.get(), pkt,
                   tas_trace::kEventDropUnknownClass, kNoClass, now_ns, 0,
                   true, 0);
      }

      bess::Packet::Free(pkt);
      continue;
    }

    EnqueuePacket(
        *schedule,
        class_index,
        pkt,
        now_ns);
  }

  const uint64_t elapsed =
      rdtsc() - cycle_start;

  process_cycles_.fetch_add(
      elapsed, std::memory_order_relaxed);

  UpdatePeak(&max_process_cycles_, elapsed);
}

int16_t TasQueue::SelectQueueDrainClass(
    const Schedule &schedule) {
  const size_t count =
      schedule.priority_order.size();

  if (count == 0) {
    return kNoClass;
  }

  for (size_t n = 0; n < count; n++) {
    const size_t pos =
        (queue_drain_cursor_ + n) % count;

    const uint8_t class_id =
        schedule.priority_order[pos];

    ClassRuntime &runtime =
        class_runtime_[class_id];

    if (runtime.queue &&
        llring_count(runtime.queue) > 0) {
      queue_drain_cursor_ =
          static_cast<uint32_t>(
              (pos + 1) % count);

      return static_cast<int16_t>(class_id);
    }
  }

  return kNoClass;
}

int16_t TasQueue::SelectStrictPriorityClass(
    const Schedule &schedule) {
  for (const uint8_t class_id :
       schedule.priority_order) {
    const ClassRuntime &runtime =
        class_runtime_[class_id];

    if (runtime.queue &&
        llring_count(runtime.queue) > 0) {
      return static_cast<int16_t>(class_id);
    }
  }

  return kNoClass;
}

int16_t TasQueue::SelectTasClass(
    const Schedule &schedule,
    uint64_t now_ns) {
  const uint64_t phase =
      PhaseNs(schedule, now_ns);

  const uint64_t slot =
      phase / schedule.slot_ns;

  if (slot >= schedule.calendar.size()) {
    return kNoClass;
  }

  const int16_t scheduled_class =
      schedule.calendar[slot];

  if (scheduled_class != kNoClass) {
    // A reserved window remains reserved even when its class queue is empty.
    // Best effort therefore cannot steal an explicitly allocated TAS window.
    return scheduled_class;
  }

  // Only residual, unreserved calendar time may serve best effort.
  return schedule.best_effort_class;
}

uint32_t TasQueue::DrainClass(
    Context *ctx,
    bess::PacketBatch *batch,
    const Schedule &schedule,
    int16_t class_index,
    uint64_t now_ns,
    uint32_t max_packets) {
  (void)ctx;

  if (class_index < 0 ||
      class_index >= static_cast<int16_t>(kMaxClasses)) {
    batch->set_cnt(0);
    return 0;
  }

  const ClassConfig &cfg =
      schedule.classes[class_index];

  if (!cfg.enabled) {
    batch->set_cnt(0);
    return 0;
  }

  ClassRuntime &runtime =
      class_runtime_[class_index];

  if (!runtime.queue) {
    batch->set_cnt(0);
    return 0;
  }

  const uint32_t dequeued =
      llring_sc_dequeue_burst(
          runtime.queue,
          reinterpret_cast<void **>(batch->pkts()),
          max_packets);

  if (dequeued == 0) {
    batch->set_cnt(0);
    return 0;
  }

  queued_packets_.fetch_sub(
      dequeued, std::memory_order_relaxed);

  const auto timestamp_offset =
      attr_offset(enqueue_ts_attr_id_);

  const bool trace_on = TraceOn();

  uint32_t output_count = 0;

  for (uint32_t i = 0; i < dequeued; i++) {
    bess::Packet *pkt =
        batch->pkts()[i];

    uint64_t hold_ns = 0;
    bool timestamp_valid = false;
    uint64_t enqueue_ns = 0;

    if (timestamp_offset >= 0) {
      enqueue_ns =
          get_attr_with_offset<uint64_t>(
              timestamp_offset, pkt);

      if (enqueue_ns != 0 &&
          enqueue_ns <= now_ns) {
        hold_ns = now_ns - enqueue_ns;
        timestamp_valid = true;

        runtime.hold_ns_sum.fetch_add(
            hold_ns, std::memory_order_relaxed);

        UpdatePeak(
            &runtime.hold_ns_max,
            hold_ns);
      }
    }

    const bool late =
        timestamp_valid &&
        cfg.max_hold_ns != 0 &&
        hold_ns > cfg.max_hold_ns;

    if (late &&
        schedule.late_policy ==
            bess::pb::TAS_LATE_DROP) {
      runtime.dropped_late.fetch_add(
          1, std::memory_order_relaxed);

      late_drops_.fetch_add(
          1, std::memory_order_relaxed);

      if (trace_on) {
        TraceEvent(&schedule, pkt, tas_trace::kEventDropLate, class_index,
                   enqueue_ns, now_ns, timestamp_valid,
                   static_cast<uint8_t>(std::min<uint32_t>(i, 255)));
      }

      bess::Packet::Free(pkt);
      continue;
    }

    if (late &&
        schedule.late_policy ==
            bess::pb::TAS_LATE_RELEASE) {
      runtime.released_late.fetch_add(
          1, std::memory_order_relaxed);

      late_releases_.fetch_add(
          1, std::memory_order_relaxed);
    }

    if (trace_on) {
      TraceEvent(&schedule, pkt,
                 late ? tas_trace::kEventReleasedLate
                      : tas_trace::kEventReleased,
                 class_index, enqueue_ns, now_ns, timestamp_valid,
                 static_cast<uint8_t>(std::min<uint32_t>(i, 255)));
    }

    batch->pkts()[output_count++] = pkt;
  }

  runtime.released.fetch_add(
      output_count, std::memory_order_relaxed);

  packets_released_.fetch_add(
      output_count, std::memory_order_relaxed);

  batch->set_cnt(output_count);

  return output_count;
}

struct task_result TasQueue::RunTask(
    Context *ctx,
    bess::PacketBatch *batch,
    void *) {
  const uint64_t cycle_start = rdtsc();

  task_calls_.fetch_add(
      1, std::memory_order_relaxed);

  auto finish =
      [this, cycle_start](
          bool block,
          uint64_t packets,
          uint64_t bits) -> task_result {
    const uint64_t elapsed =
        rdtsc() - cycle_start;

    task_cycles_.fetch_add(
        elapsed, std::memory_order_relaxed);

    UpdatePeak(&max_task_cycles_, elapsed);

    return {
        .block = block,
        .packets = static_cast<uint32_t>(packets),
        .bits = bits,
    };
  };

  if (children_overload_ > 0) {
    return finish(true, 0, 0);
  }

  const auto schedule = LoadSchedule();

  if (!schedule ||
      schedule->mode ==
          bess::pb::TAS_MODE_PASSTHROUGH) {
    return finish(true, 0, 0);
  }

  if (queued_packets_.load(
          std::memory_order_relaxed) == 0) {
    return finish(true, 0, 0);
  }

  struct timespec wall_time;
  clock_gettime(CLOCK_REALTIME, &wall_time);
  const uint64_t now_ns =
      static_cast<uint64_t>(wall_time.tv_sec) * 1000000000ULL +
      static_cast<uint64_t>(wall_time.tv_nsec);

  int16_t selected_class = kNoClass;

  switch (schedule->mode) {
    case bess::pb::TAS_MODE_QUEUE_DRAIN:
      selected_class =
          SelectQueueDrainClass(*schedule);
      break;

    case bess::pb::TAS_MODE_STRICT_PRIORITY:
      selected_class =
          SelectStrictPriorityClass(*schedule);
      break;

    case bess::pb::TAS_MODE_TAS:
      selected_class =
          SelectTasClass(*schedule, now_ns);
      break;

    case bess::pb::TAS_MODE_PASSTHROUGH:
    default:
      return finish(true, 0, 0);
  }

  // TAS intentionally remains runnable while packets wait for a future gate.
  // This avoids sleeping through the beginning of the next window.
  if (selected_class == kNoClass) {
    return finish(false, 0, 0);
  }

  const uint32_t released =
      DrainClass(
          ctx,
          batch,
          *schedule,
          selected_class,
          now_ns,
          burst_);

  if (released == 0) {
    const bool no_backlog =
        queued_packets_.load(
            std::memory_order_relaxed) == 0;

    return finish(no_backlog, 0, 0);
  }

  uint64_t total_bytes = 0;

  for (uint32_t i = 0; i < released; i++) {
    bess::Packet *pkt =
        batch->pkts()[i];

    total_bytes += pkt->total_len();

    if (prefetch_) {
      rte_prefetch0(pkt->head_data());
    }
  }

  const uint64_t bits =
      (total_bytes +
       static_cast<uint64_t>(released) *
           kPacketOverheadBytes) *
      8;

  // Stop TAS cycle accounting before executing downstream modules.
  const uint64_t elapsed =
      rdtsc() - cycle_start;

  task_cycles_.fetch_add(
      elapsed, std::memory_order_relaxed);

  UpdatePeak(&max_task_cycles_, elapsed);

  RunNextModule(ctx, batch);

  return {
      .block = false,
      .packets = released,
      .bits = bits,
  };
}

CommandResponse TasQueue::CommandSetSchedule(
    const bess::pb::TasQueueCommandSetScheduleArg &arg) {
  // Runtime reconfiguration between experiments is deterministic only when
  // packets from the previous schedule are no longer queued.
  if (queued_packets_.load(
          std::memory_order_relaxed) != 0) {
    return CommandFailure(
        EBUSY,
        "cannot replace TAS schedule while packets are queued");
  }

  const uint64_t next_generation =
      schedule_generation_.load(
          std::memory_order_relaxed) +
      1;

  std::shared_ptr<const Schedule> replacement;

  CommandResponse err =
      BuildRuntimeSchedule(
          arg,
          next_generation,
          &replacement);

  if (err.error().code() != 0) {
    return err;
  }

  std::atomic_store_explicit(
      &schedule_,
      replacement,
      std::memory_order_release);

  schedule_generation_.store(
      next_generation,
      std::memory_order_relaxed);

  queue_drain_cursor_ = 0;

  return CommandSuccess();
}

CommandResponse TasQueue::CommandSetMode(
    const bess::pb::TasQueueCommandSetModeArg &arg) {
  if (!ValidMode(arg.mode())) {
    return CommandFailure(EINVAL, "invalid TAS mode");
  }

  if (queued_packets_.load(
          std::memory_order_relaxed) != 0) {
    return CommandFailure(
        EBUSY,
        "cannot change scheduler mode while packets are queued");
  }

  const auto current = LoadSchedule();

  if (!current) {
    return CommandFailure(
        EINVAL, "TAS schedule is not initialized");
  }

  auto replacement =
      std::make_shared<Schedule>(*current);

  replacement->mode = arg.mode();

  const uint64_t next_generation =
      schedule_generation_.load(
          std::memory_order_relaxed) +
      1;

  replacement->generation =
      next_generation;

  std::shared_ptr<const Schedule>
      replacement_const = replacement;

  std::atomic_store_explicit(
      &schedule_,
      replacement_const,
      std::memory_order_release);

  schedule_generation_.store(
      next_generation,
      std::memory_order_relaxed);

  queue_drain_cursor_ = 0;

  return CommandSuccess();
}

CommandResponse TasQueue::CommandGetSchedule(
    const bess::pb::EmptyArg &) {
  const auto schedule = LoadSchedule();

  if (!schedule) {
    return CommandFailure(
        EINVAL, "TAS schedule is not initialized");
  }

  bess::pb::TasQueueCommandGetScheduleResponse response;

  response.set_hyperperiod_ns(
      schedule->hyperperiod_ns);

  response.set_slot_ns(
      schedule->slot_ns);

  response.set_phase_offset_ns(
      schedule->phase_offset_ns);

  response.set_late_policy(
      schedule->late_policy);

  response.set_mode(
      schedule->mode);

  response.set_class_attr(
      class_attr_name_);

  response.set_schedule_generation(
      schedule->generation);

  for (uint32_t class_id = 0;
       class_id < kMaxClasses;
       class_id++) {
    const ClassConfig &cfg =
        schedule->classes[class_id];

    if (!cfg.enabled) {
      continue;
    }

    auto *dst = response.add_classes();

    dst->set_class_id(class_id);
    dst->set_qfi(cfg.qfi);
    dst->set_enabled(cfg.enabled);
    dst->set_best_effort(cfg.best_effort);
    dst->set_window_start_ns(
        cfg.window_start_ns);
    dst->set_window_end_ns(
        cfg.window_end_ns);
    dst->set_max_hold_ns(
        cfg.max_hold_ns);
    dst->set_priority(
        cfg.priority);
    dst->set_queue_size(
        cfg.queue_limit);
  }

  return CommandSuccess(response);
}

CommandResponse TasQueue::CommandGetStatus(
    const bess::pb::EmptyArg &) {
  const auto schedule = LoadSchedule();

  if (!schedule) {
    return CommandFailure(
        EINVAL, "TAS schedule is not initialized");
  }

  bess::pb::TasQueueCommandGetStatusResponse response;

  response.set_mode(schedule->mode);

  response.set_schedule_generation(
      schedule->generation);

  response.set_active_classes(
      schedule->active_classes);

  response.set_process_calls(
      process_calls_.load(
          std::memory_order_relaxed));

  response.set_task_calls(
      task_calls_.load(
          std::memory_order_relaxed));

  response.set_packets_seen(
      packets_seen_.load(
          std::memory_order_relaxed));

  response.set_packets_enqueued(
      packets_enqueued_.load(
          std::memory_order_relaxed));

  response.set_packets_released(
      packets_released_.load(
          std::memory_order_relaxed));

  response.set_packets_passthrough(
      packets_passthrough_.load(
          std::memory_order_relaxed));

  response.set_unknown_class_drops(
      unknown_class_drops_.load(
          std::memory_order_relaxed));

  response.set_queue_full_drops(
      queue_full_drops_.load(
          std::memory_order_relaxed));

  response.set_late_drops(
      late_drops_.load(
          std::memory_order_relaxed));

  response.set_late_releases(
      late_releases_.load(
          std::memory_order_relaxed));

  response.set_process_cycles(
      process_cycles_.load(
          std::memory_order_relaxed));

  response.set_task_cycles(
      task_cycles_.load(
          std::memory_order_relaxed));

  response.set_max_process_cycles(
      max_process_cycles_.load(
          std::memory_order_relaxed));

  response.set_max_task_cycles(
      max_task_cycles_.load(
          std::memory_order_relaxed));

  for (uint32_t class_id = 0;
       class_id < kMaxClasses;
       class_id++) {
    const ClassConfig &cfg =
        schedule->classes[class_id];

    if (!cfg.enabled) {
      continue;
    }

    const ClassRuntime &runtime =
        class_runtime_[class_id];

    auto *status =
        response.add_classes();

    status->set_class_id(class_id);
    status->set_qfi(cfg.qfi);
    status->set_enabled(cfg.enabled);
    status->set_best_effort(
        cfg.best_effort);

    status->set_queue_count(
        runtime.queue
            ? llring_count(runtime.queue)
            : 0);

    status->set_queue_size(
        cfg.queue_limit);

    status->set_peak_occupancy(
        runtime.peak_occupancy.load(
            std::memory_order_relaxed));

    status->set_enqueued(
        runtime.enqueued.load(
            std::memory_order_relaxed));

    status->set_released(
        runtime.released.load(
            std::memory_order_relaxed));

    status->set_dropped_full(
        runtime.dropped_full.load(
            std::memory_order_relaxed));

    status->set_dropped_late(
        runtime.dropped_late.load(
            std::memory_order_relaxed));

    status->set_released_late(
        runtime.released_late.load(
            std::memory_order_relaxed));

    status->set_hold_ns_sum(
        runtime.hold_ns_sum.load(
            std::memory_order_relaxed));

    status->set_hold_ns_max(
        runtime.hold_ns_max.load(
            std::memory_order_relaxed));
  }

  return CommandSuccess(response);
}

void TasQueue::ResetStats() {
  process_calls_.store(
      0, std::memory_order_relaxed);

  task_calls_.store(
      0, std::memory_order_relaxed);

  packets_seen_.store(
      0, std::memory_order_relaxed);

  packets_enqueued_.store(
      0, std::memory_order_relaxed);

  packets_released_.store(
      0, std::memory_order_relaxed);

  packets_passthrough_.store(
      0, std::memory_order_relaxed);

  unknown_class_drops_.store(
      0, std::memory_order_relaxed);

  queue_full_drops_.store(
      0, std::memory_order_relaxed);

  late_drops_.store(
      0, std::memory_order_relaxed);

  late_releases_.store(
      0, std::memory_order_relaxed);

  process_cycles_.store(
      0, std::memory_order_relaxed);

  task_cycles_.store(
      0, std::memory_order_relaxed);

  max_process_cycles_.store(
      0, std::memory_order_relaxed);

  max_task_cycles_.store(
      0, std::memory_order_relaxed);

  for (auto &runtime : class_runtime_) {
    runtime.peak_occupancy.store(
        0, std::memory_order_relaxed);

    runtime.enqueued.store(
        0, std::memory_order_relaxed);

    runtime.released.store(
        0, std::memory_order_relaxed);

    runtime.dropped_full.store(
        0, std::memory_order_relaxed);

    runtime.dropped_late.store(
        0, std::memory_order_relaxed);

    runtime.released_late.store(
        0, std::memory_order_relaxed);

    runtime.hold_ns_sum.store(
        0, std::memory_order_relaxed);

    runtime.hold_ns_max.store(
        0, std::memory_order_relaxed);
  }
}

CommandResponse TasQueue::CommandResetStats(
    const bess::pb::EmptyArg &) {
  if (queued_packets_.load(
          std::memory_order_relaxed) != 0) {
    return CommandFailure(
        EBUSY,
        "cannot reset TAS statistics while packets are queued");
  }

  ResetStats();
  return CommandSuccess();
}

std::string TasQueue::GetDesc() const {
  const auto schedule = LoadSchedule();

  if (!schedule) {
    return "uninitialized";
  }

  std::ostringstream out;

  out << "mode=";

  switch (schedule->mode) {
    case bess::pb::TAS_MODE_PASSTHROUGH:
      out << "passthrough";
      break;

    case bess::pb::TAS_MODE_QUEUE_DRAIN:
      out << "queue_drain";
      break;

    case bess::pb::TAS_MODE_STRICT_PRIORITY:
      out << "strict_priority";
      break;

    case bess::pb::TAS_MODE_TAS:
      out << "tas";
      break;

    default:
      out << "unknown";
      break;
  }

  out << " classes="
      << schedule->active_classes
      << " backlog="
      << queued_packets_.load(
             std::memory_order_relaxed)
      << " generation="
      << schedule->generation;

  return out.str();
}

CheckConstraintResult
TasQueue::CheckModuleConstraints() const {
  CheckConstraintResult status = CHECK_OK;

  // Same queueing model as BESS Queue:
  // multiple producers are allowed, but RunTask is a single consumer.
  if (num_active_tasks() - tasks().size() < 1) {
    LOG(ERROR)
        << "TasQueue has no producer";

    status = CHECK_NONFATAL_ERROR;
  }

  if (tasks().size() > 1) {
    LOG(ERROR)
        << "TasQueue has more than one consumer: "
        << name();

    return CHECK_FATAL_ERROR;
  }

  return status;
}

// ---------------------------------------------------------------------------
// Per-packet trace
// ---------------------------------------------------------------------------

void TasQueue::TraceEvent(const Schedule *schedule, bess::Packet *pkt,
                          uint8_t event, int16_t class_index, uint64_t q_ns,
                          uint64_t r_ns, bool q_valid, uint8_t burst_pos) {
  tas_probe::ProbeInfo info;
  const bool probe = tas_probe::ParseFrame(
      pkt->head_data<const uint8_t *>(),
      static_cast<size_t>(pkt->head_len()), &info);

  if (!probe && !trace_untagged_) {
    trace_untagged_skipped_.fetch_add(1, std::memory_order_relaxed);
    return;
  }

  const uint64_t idx =
      trace_next_.fetch_add(1, std::memory_order_relaxed);

  if (trace_buf_ == nullptr || idx >= trace_capacity_) {
    trace_overflow_.fetch_add(1, std::memory_order_relaxed);
    return;
  }

  tas_trace::Record &rec = trace_buf_[idx];

  rec.q_ns = q_ns;
  rec.r_ns = r_ns;
  rec.probe_id = probe ? info.probe_id : 0;
  rec.run_tag = probe ? info.run_tag : 0;

  uint32_t q_phase = 0;
  uint32_t r_phase = 0;
  uint32_t generation = 0;
  uint8_t mode = 0;

  if (schedule != nullptr && schedule->hyperperiod_ns != 0) {
    if (q_valid && q_ns != 0) {
      q_phase = static_cast<uint32_t>(PhaseNs(*schedule, q_ns));
    }
    if (r_ns != 0) {
      r_phase = static_cast<uint32_t>(PhaseNs(*schedule, r_ns));
    }
    generation = static_cast<uint32_t>(schedule->generation);
    mode = static_cast<uint8_t>(schedule->mode);
  }

  rec.q_phase_ns = q_phase;
  rec.r_phase_ns = r_phase;
  rec.schedule_generation = generation;
  rec.wire_len = static_cast<uint16_t>(
      std::min<int>(pkt->total_len(), 0xffff));

  const auto class_offset = attr_offset(class_attr_id_);
  rec.class_value =
      class_offset >= 0 ? get_attr_with_offset<uint8_t>(class_offset, pkt)
                        : 0;
  rec.class_index = static_cast<int8_t>(class_index);
  rec.mode = mode;

  uint8_t flags = 0;
  if (probe) {
    flags |= tas_trace::kFlagProbeValid;
    if (info.encapsulated) {
      flags |= tas_trace::kFlagEncapsulated;
    }
  }
  if (q_valid && q_ns != 0) {
    flags |= tas_trace::kFlagQValid;
  }
  rec.flags = flags;
  rec.burst_pos = burst_pos;
  rec.reserved = 0;

  // event != 0 marks the record complete.
  __atomic_store_n(&rec.event, event, __ATOMIC_RELEASE);
}

void TasQueue::TraceRelease() {
  trace_enabled_.store(false, std::memory_order_release);
  std::free(trace_buf_);
  trace_buf_ = nullptr;
  trace_capacity_ = 0;
  trace_next_.store(0, std::memory_order_relaxed);
  trace_overflow_.store(0, std::memory_order_relaxed);
  trace_untagged_skipped_.store(0, std::memory_order_relaxed);
}

CommandResponse TasQueue::CommandTraceStart(
    const bess::pb::TasQueueCommandTraceStartArg &arg) {
  if (queued_packets_.load(std::memory_order_relaxed) != 0) {
    return CommandFailure(
        EBUSY, "cannot start a trace while packets are queued");
  }

  const uint64_t capacity =
      arg.capacity() == 0 ? kDefaultTraceCapacity : arg.capacity();

  if (capacity > kMaxTraceCapacity) {
    return CommandFailure(EINVAL, "trace capacity must be in [1,%llu]",
                          static_cast<unsigned long long>(kMaxTraceCapacity));
  }

  trace_enabled_.store(false, std::memory_order_release);

  if (trace_buf_ == nullptr || trace_capacity_ != capacity) {
    TraceRelease();

    auto *buf = static_cast<tas_trace::Record *>(
        std::calloc(capacity, sizeof(tas_trace::Record)));

    if (buf == nullptr) {
      return CommandFailure(ENOMEM, "cannot allocate %llu trace records",
                            static_cast<unsigned long long>(capacity));
    }

    trace_buf_ = buf;
    trace_capacity_ = capacity;
  } else {
    std::memset(static_cast<void *>(trace_buf_), 0,
                capacity * sizeof(tas_trace::Record));
  }

  trace_untagged_ = arg.trace_untagged();
  trace_next_.store(0, std::memory_order_relaxed);
  trace_overflow_.store(0, std::memory_order_relaxed);
  trace_untagged_skipped_.store(0, std::memory_order_relaxed);
  trace_start_ns_ = RealtimeNs();
  trace_stop_ns_ = 0;

  trace_enabled_.store(true, std::memory_order_release);

  return CommandTraceStatus(bess::pb::EmptyArg());
}

CommandResponse TasQueue::CommandTraceStop(const bess::pb::EmptyArg &) {
  if (TraceOn()) {
    trace_enabled_.store(false, std::memory_order_release);
    trace_stop_ns_ = RealtimeNs();
  }

  return CommandTraceStatus(bess::pb::EmptyArg());
}

CommandResponse TasQueue::CommandTraceStatus(const bess::pb::EmptyArg &) {
  bess::pb::TasQueueCommandTraceStatusResponse response;

  const uint64_t claimed = trace_next_.load(std::memory_order_relaxed);

  response.set_enabled(TraceOn());
  response.set_capacity(trace_capacity_);
  response.set_claimed(claimed);
  response.set_recorded(std::min(claimed, trace_capacity_));
  response.set_overflow(trace_overflow_.load(std::memory_order_relaxed));
  response.set_untagged_skipped(
      trace_untagged_skipped_.load(std::memory_order_relaxed));
  response.set_trace_untagged(trace_untagged_);
  response.set_start_realtime_ns(trace_start_ns_);
  response.set_stop_realtime_ns(trace_stop_ns_);
  response.set_record_bytes(sizeof(tas_trace::Record));
  response.set_backlog(queued_packets_.load(std::memory_order_relaxed));

  return CommandSuccess(response);
}

CommandResponse TasQueue::CommandTraceDump(
    const bess::pb::TasQueueCommandTraceDumpArg &arg) {
  if (TraceOn()) {
    return CommandFailure(EBUSY, "stop the trace before dumping it");
  }

  if (trace_buf_ == nullptr) {
    return CommandFailure(EINVAL, "no trace buffer; run trace_start first");
  }

  const std::string &path = arg.path();

  if (path.compare(0, 5, "/tmp/") != 0 ||
      path.find("..") != std::string::npos || path.size() > 1024) {
    return CommandFailure(EINVAL,
                          "path must be an absolute path under /tmp/");
  }

  const uint64_t recorded =
      std::min(trace_next_.load(std::memory_order_relaxed), trace_capacity_);

  uint64_t unwritten = 0;
  for (uint64_t i = 0; i < recorded; i++) {
    if (trace_buf_[i].event == tas_trace::kEventUnwritten) {
      unwritten++;
    }
  }

  tas_trace::FileHeader header;
  std::memset(&header, 0, sizeof(header));
  std::memcpy(header.magic, tas_trace::kFileMagic, sizeof(header.magic));
  header.version = tas_trace::kFileVersion;
  header.record_bytes = sizeof(tas_trace::Record);
  header.capacity = trace_capacity_;
  header.recorded = recorded;
  header.overflow = trace_overflow_.load(std::memory_order_relaxed);
  header.untagged_skipped =
      trace_untagged_skipped_.load(std::memory_order_relaxed);
  header.start_realtime_ns = trace_start_ns_;
  header.stop_realtime_ns = trace_stop_ns_;
  header.dump_realtime_ns = RealtimeNs();
  header.trace_untagged = trace_untagged_ ? 1 : 0;
  header.unwritten = unwritten;

  const auto schedule = LoadSchedule();
  if (schedule) {
    header.hyperperiod_ns = schedule->hyperperiod_ns;
    header.phase_offset_ns = schedule->phase_offset_ns;
    header.slot_ns = schedule->slot_ns;
    header.mode_at_dump = static_cast<uint32_t>(schedule->mode);
  }

  FILE *fp = std::fopen(path.c_str(), "wb");
  if (fp == nullptr) {
    return CommandFailure(errno, "cannot open %s", path.c_str());
  }

  bool ok = std::fwrite(&header, sizeof(header), 1, fp) == 1;
  if (ok && recorded > 0) {
    ok = std::fwrite(trace_buf_, sizeof(tas_trace::Record), recorded, fp) ==
         recorded;
  }
  if (std::fclose(fp) != 0) {
    ok = false;
  }

  if (!ok) {
    return CommandFailure(EIO, "short write to %s", path.c_str());
  }

  bess::pb::TasQueueCommandTraceDumpResponse response;
  response.set_path(path);
  response.set_records(recorded);
  response.set_overflow(header.overflow);
  response.set_unwritten(unwritten);
  response.set_untagged_skipped(header.untagged_skipped);
  response.set_bytes(sizeof(header) + recorded * sizeof(tas_trace::Record));

  return CommandSuccess(response);
}

CommandResponse TasQueue::CommandTraceFree(const bess::pb::EmptyArg &) {
  TraceRelease();
  return CommandSuccess();
}

ADD_MODULE(
    TasQueue,
    "tas_queue",
    "runtime-configurable time-aware scheduler with per-class queues")
