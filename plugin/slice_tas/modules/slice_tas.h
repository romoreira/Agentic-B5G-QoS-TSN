// SPDX-License-Identifier: Apache-2.0
// SliceTAS: KeepON-inspired time-aware UPF egress shaper (BESS plugin)
//
// PHASE 1 (this file): passthrough + scaffolding.
//  - Module is a task module (is_task_ = true), attached to a dedicated worker.
//  - ProcessBatch currently forwards immediately (passthrough). The per-QFI
//    queue plumbing is declared but only activated in later phases.
//  - RunTask is present and returns block=false (always-active "ring"), but in
//    Phase 1 it has nothing queued, so it just keeps the task alive without
//    emitting (the forwarding happens in ProcessBatch passthrough).
//
// Design references (verified against omec-project/bess source):
//  - queue.h  : task module pattern (is_task_, RunTask, ProcessBatch, llring)
//  - source.cc: always-active RunTask returning block=false (the "ring")
//  - qos.cc   : reading named metadata attribute ('qfi') via AddMetadataAttr/get_attr

#ifndef BESS_PLUGINS_SLICE_TAS_H_
#define BESS_PLUGINS_SLICE_TAS_H_

#include <string>
#include <vector>

#include "../kmod/llring.h"
#include "module.h"
#include "pb/slice_tas_msg.pb.h"

static const size_t kMaxCriticalFlows = 8;

class SliceTAS final : public Module {
 public:
  static const Commands cmds;

  SliceTAS()
      : Module(),
        passthrough_(true),
        qfi_attr_id_(-1),
        n_flows_(0),
        hyperperiod_ns_(0),
        slot_ns_(0),
        queue_size_(0),
        be_queue_(nullptr),
        stats_() {
    is_task_ = true;            // this module owns a task (like Queue/Source)
    propagate_workers_ = false; // do not propagate; we pin it to a worker
    max_allowed_workers_ = Worker::kMaxWorkers;
    for (size_t i = 0; i < kMaxCriticalFlows; i++) {
      flow_q_[i] = nullptr;
      flow_qfi_[i] = 0;
    }
  }

  CommandResponse Init(const slicetas::pb::SliceTASArg &arg);
  void DeInit() override;

  void ProcessBatch(Context *ctx, bess::PacketBatch *batch) override;
  struct task_result RunTask(Context *ctx, bess::PacketBatch *batch,
                             void *arg) override;

  std::string GetDesc() const override;

  CommandResponse CommandSetGCL(const slicetas::pb::SliceTASCommandSetGCLArg &arg);
  CommandResponse CommandGetStats(
      const slicetas::pb::SliceTASCommandGetStatsArg &arg);

 private:
  struct llring *AllocQueue(uint32_t slots);

  // Phase 1: when true, ProcessBatch forwards immediately (no queueing/gating).
  bool passthrough_;

  // Metadata attribute id for 'qfi' (resolved in Init; -1 if not present).
  int qfi_attr_id_;

  // Critical-flow queues (one per configured QFI) + best-effort queue.
  size_t n_flows_;
  uint32_t flow_qfi_[kMaxCriticalFlows];
  struct llring *flow_q_[kMaxCriticalFlows];
  struct llring *be_queue_;

  // Gate schedule parameters (used from Phase 5 onward).
  uint64_t hyperperiod_ns_;
  uint64_t slot_ns_;
  uint32_t queue_size_;

  // Counters (diagnostic).
  struct {
    uint64_t seen;
    uint64_t forwarded;
    uint64_t enqueued;
    uint64_t dequeued;
    uint64_t dropped;
    uint64_t dummies;
  } stats_;

  slicetas::pb::SliceTASArg init_arg_;
};

#endif  // BESS_PLUGINS_SLICE_TAS_H_
