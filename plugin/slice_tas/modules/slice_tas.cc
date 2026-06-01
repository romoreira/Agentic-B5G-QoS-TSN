// SPDX-License-Identifier: Apache-2.0
// SliceTAS: KeepON-inspired time-aware UPF egress shaper (BESS plugin)
//
// PHASE 1 IMPLEMENTATION: passthrough end-to-end.
//   Init       : parse config, resolve 'qfi' metadata attr, allocate queues
//                (queues allocated but unused in Phase 1), prepare counters.
//   ProcessBatch: in passthrough mode, forward the batch immediately to the
//                next module (this is what makes Stage-1 reachability work).
//   RunTask    : always-active task (block=false). In Phase 1 there is nothing
//                in the queues, so it simply keeps the task scheduled. Real
//                gate/dummy emission is added in later phases.
//
// Switching passthrough off (later phases) makes ProcessBatch enqueue by QFI
// and RunTask drain per the gate schedule. All scaffolding is already here.

#include "slice_tas.h"

#include <cstdlib>

#include "utils/format.h"

using bess::metadata::Attribute;

const Commands SliceTAS::cmds = {
    {"set_gcl", "SliceTASCommandSetGCLArg",
     MODULE_CMD_FUNC(&SliceTAS::CommandSetGCL), Command::THREAD_UNSAFE},
    {"get_stats", "SliceTASCommandGetStatsArg",
     MODULE_CMD_FUNC(&SliceTAS::CommandGetStats), Command::THREAD_SAFE},
};

struct llring *SliceTAS::AllocQueue(uint32_t slots) {
  // single-producer/single-consumer ring, same pattern as queue.cc
  int bytes = llring_bytes_with_slots(slots);
  struct llring *r =
      reinterpret_cast<llring *>(std::aligned_alloc(alignof(llring), bytes));
  if (!r) {
    return nullptr;
  }
  if (llring_init(r, slots, 1, 1) != 0) {
    std::free(r);
    return nullptr;
  }
  return r;
}

CommandResponse SliceTAS::Init(const slicetas::pb::SliceTASArg &arg) {
  init_arg_ = arg;

  // Resolve the 'qfi' metadata attribute written upstream by appQERLookup.
  // 1 byte, read-only. If absent, we still run in passthrough (qfi_attr_id_=-1).
  qfi_attr_id_ = AddMetadataAttr("qfi", 1, Attribute::AccessMode::kRead);
  // Note: a negative id here is tolerated in Phase 1 (pure passthrough).

  hyperperiod_ns_ = arg.hyperperiod_ns();
  slot_ns_ = arg.slot_ns();
  queue_size_ = arg.queue_size() ? arg.queue_size() : 1024;

  // Allocate one queue per critical flow + a best-effort queue.
  // (Unused while passthrough_ == true, but validated here so later phases
  // don't need a reconfiguration round-trip.)
  n_flows_ = std::min<size_t>(arg.flows_size(), kMaxCriticalFlows);
  for (size_t i = 0; i < n_flows_; i++) {
    flow_qfi_[i] = arg.flows(i).qfi();
    flow_q_[i] = AllocQueue(queue_size_);
    if (!flow_q_[i]) {
      return CommandFailure(ENOMEM, "failed to allocate queue for flow %zu", i);
    }
  }
  be_queue_ = AllocQueue(queue_size_);
  if (!be_queue_) {
    return CommandFailure(ENOMEM, "failed to allocate best-effort queue");
  }

  // Phase 1: stay in passthrough. Later phases flip this off (via a command or
  // a config field) once queueing/gating is validated.
  passthrough_ = true;

  stats_ = {};
  return CommandSuccess();
}

void SliceTAS::DeInit() {
  for (size_t i = 0; i < n_flows_; i++) {
    if (flow_q_[i]) {
      bess::Packet *pkt;
      while (llring_sc_dequeue(flow_q_[i], (void **)&pkt) == 0) {
        bess::Packet::Free(pkt);
      }
      std::free(flow_q_[i]);
      flow_q_[i] = nullptr;
    }
  }
  if (be_queue_) {
    bess::Packet *pkt;
    while (llring_sc_dequeue(be_queue_, (void **)&pkt) == 0) {
      bess::Packet::Free(pkt);
    }
    std::free(be_queue_);
    be_queue_ = nullptr;
  }
}

void SliceTAS::ProcessBatch(Context *ctx, bess::PacketBatch *batch) {
  stats_.seen += batch->cnt();

  if (passthrough_) {
    // Stage-1 reachability: forward immediately, do not touch timing.
    stats_.forwarded += batch->cnt();
    RunNextModule(ctx, batch);
    return;
  }

  // ---- Later phases (inactive in Phase 1) -------------------------------
  // Enqueue each packet into its QFI queue (or best-effort), drop if full.
  for (int i = 0; i < batch->cnt(); i++) {
    bess::Packet *pkt = batch->pkts()[i];
    struct llring *dst = be_queue_;
    if (qfi_attr_id_ >= 0) {
      uint8_t qfi = get_attr<uint8_t>(this, qfi_attr_id_, pkt);
      for (size_t f = 0; f < n_flows_; f++) {
        if (flow_qfi_[f] == qfi) {
          dst = flow_q_[f];
          break;
        }
      }
    }
    if (llring_sp_enqueue(dst, pkt) != 0) {
      stats_.dropped++;
      bess::Packet::Free(pkt);
    } else {
      stats_.enqueued++;
    }
  }
  // RunTask drains according to the gate schedule (added in later phases).
}

struct task_result SliceTAS::RunTask(Context *ctx, bess::PacketBatch *batch,
                                     void *) {
  // PHASE 1: the task is alive but forwarding happens in ProcessBatch
  // passthrough. There is nothing queued, so emit nothing this tick.
  // We return block=false so the scheduler keeps calling us (the "ring"
  // becomes a real continuous loop once dummy/gate emission is enabled).
  if (passthrough_) {
    batch->set_cnt(0);
    return {.block = false, .packets = 0, .bits = 0};
  }

  // ---- Later phases (inactive in Phase 1) -------------------------------
  // 1) now = scheduling clock (tsc or byte-service)
  // 2) flow = gate window active at (now % hyperperiod)
  // 3) dequeue from flow_q_[flow] (EDF), else best-effort, else dummy
  // 4) RunNextModule(ctx, batch); update counters
  // 5) return {.block=false, ...}  (never block during experiments)
  batch->set_cnt(0);
  return {.block = false, .packets = 0, .bits = 0};
}

std::string SliceTAS::GetDesc() const {
  return bess::utils::Format("seen=%lu fwd=%lu enq=%lu deq=%lu drop=%lu",
                             stats_.seen, stats_.forwarded, stats_.enqueued,
                             stats_.dequeued, stats_.dropped);
}

CommandResponse SliceTAS::CommandSetGCL(
    const slicetas::pb::SliceTASCommandSetGCLArg &arg) {
  hyperperiod_ns_ = arg.hyperperiod_ns();
  // Phase 1: accept and store; gate logic applies in later phases.
  return CommandSuccess();
}

CommandResponse SliceTAS::CommandGetStats(
    const slicetas::pb::SliceTASCommandGetStatsArg &) {
  // Phase 1: stats are exposed via GetDesc (bessctl show module). A structured
  // response message can be added when the stats proto is extended.
  return CommandSuccess();
}

ADD_MODULE(SliceTAS, "slice_tas",
           "KeepON-inspired time-aware UPF egress shaper (Phase 1: passthrough)")
