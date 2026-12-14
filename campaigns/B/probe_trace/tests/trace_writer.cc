// Offline test helper: parse frames with the real tas_probe::ParseFrame and
// write a trace file with the real tas_trace::Record / FileHeader layout.
//
// stdin: lines "<hex frame> <event> <q_ns> <r_ns> <q_phase> <r_phase> <qfi>"
// argv[1]: output trace path; argv[2]: overflow count to put in the header.
// Prints one line per frame: "ok <run_tag> <probe_id> <encap>" or "noprobe".

#include <cstdio>
#include <cstdlib>
#include <cstring>
#include <iostream>
#include <sstream>
#include <string>
#include <vector>

#include "tas_probe.h"
#include "tas_trace_format.h"

static std::vector<uint8_t> Unhex(const std::string &h) {
  std::vector<uint8_t> out(h.size() / 2);
  for (size_t i = 0; i < out.size(); i++) {
    out[i] = static_cast<uint8_t>(std::stoul(h.substr(2 * i, 2), nullptr, 16));
  }
  return out;
}

int main(int argc, char **argv) {
  if (argc < 3) return 2;
  std::vector<tas_trace::Record> recs;
  std::string line;
  while (std::getline(std::cin, line)) {
    std::istringstream in(line);
    std::string hex;
    unsigned event, qfi;
    unsigned long long q, r, qp, rp;
    in >> hex >> event >> q >> r >> qp >> rp >> qfi;
    const auto frame = Unhex(hex);
    tas_probe::ProbeInfo info;
    const bool ok = tas_probe::ParseFrame(frame.data(), frame.size(), &info);
    if (!ok) {
      std::cout << "noprobe\n";
      continue;
    }
    std::cout << "ok " << info.run_tag << " " << info.probe_id << " "
              << (info.encapsulated ? 1 : 0) << "\n";
    if (event == 255) continue;  // parse-only line
    tas_trace::Record rec;
    std::memset(&rec, 0, sizeof(rec));
    rec.q_ns = q;
    rec.r_ns = r;
    rec.probe_id = info.probe_id;
    rec.run_tag = info.run_tag;
    rec.q_phase_ns = static_cast<uint32_t>(qp);
    rec.r_phase_ns = static_cast<uint32_t>(rp);
    rec.schedule_generation = 2;
    rec.wire_len = static_cast<uint16_t>(frame.size());
    rec.class_value = static_cast<uint8_t>(qfi);
    rec.class_index = static_cast<int8_t>(qfi);
    rec.event = static_cast<uint8_t>(event);
    rec.mode = 3;
    rec.flags = tas_trace::kFlagProbeValid | tas_trace::kFlagQValid |
                (info.encapsulated ? tas_trace::kFlagEncapsulated : 0);
    recs.push_back(rec);
  }
  tas_trace::FileHeader h;
  std::memset(&h, 0, sizeof(h));
  std::memcpy(h.magic, tas_trace::kFileMagic, 8);
  h.version = tas_trace::kFileVersion;
  h.record_bytes = sizeof(tas_trace::Record);
  h.capacity = recs.size() + 10;
  h.recorded = recs.size();
  h.overflow = std::strtoull(argv[2], nullptr, 10);
  h.hyperperiod_ns = 1000000;
  h.slot_ns = 1000;
  h.mode_at_dump = 3;
  FILE *fp = std::fopen(argv[1], "wb");
  if (!fp) return 1;
  std::fwrite(&h, sizeof(h), 1, fp);
  if (!recs.empty()) std::fwrite(recs.data(), sizeof(recs[0]), recs.size(), fp);
  std::fclose(fp);
  return 0;
}
