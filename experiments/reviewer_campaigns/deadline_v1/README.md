# TAS-UPF Deadline / Hard-Real-Time Campaign V1

## Non-destructive isolation
The completed 400-run V4 results remain in:
`~/Agentic-B5G-QoS-TSN/results/reviewer_campaigns_paper_v4`

This package writes ONLY to:
`~/Agentic-B5G-QoS-TSN/results/tas_upf_deadline_campaign_v1`

The runner has an explicit safety guard and aborts if its output root is not exactly the new isolated path. It never deletes or reuses the V4 result directory.

The frozen V4 capacity reference is reused: `R_eff = 1062.5 Mbps`. No new calibration is performed.

## Deadline definition
For class c: `D_c = T - w_c`, the closed-gate interval / no-backlog worst-case gate wait.
TasQueue uses `late_policy = RELEASE` and `max_hold = D_c`, so late packets are counted but still released. Thus `DMR = released_late / released` without changing the traffic dynamics. Queue-full drops are recorded separately.

## Matrix (10 repetitions each)
- e2e_reference: passthrough vs TAS, K=3, T=1 ms, rho=0.5 -> 20
- deadline_hyperperiod: T={200,500,1000,2000} us, rho=0.5 -> 40
- deadline_load: rho={0.25,0.50,0.75,0.90,1.00,1.05,1.10,1.25} -> 80
- deadline_traffic: CBR, Poisson approximation, ON/OFF at rho=0.90 -> 30
- deadline_scalability: K={2,4,8,16,32,63}, T=2016 us, rho=0.5 -> 60
Total: 230 scientific runs + one smoke.

## New metrics
Per class: scheduler_deadline_us, gate_window_us, closed_interval_us, tas_released_late, deadline_misses, deadline_miss_ratio, deadline_margin_us, deadline_all_met, hold mean/max, native E2E avg/min/max/jitter, probe delivery, queue/full/UPF drops.
Per run: deadline_misses_total, deadline_miss_ratio, deadline_all_met, deadline_worst_margin_us, e2e_latency_max_us, e2e_jitter_mean_us.

## Install
```bash
cd ~
mkdir -p tas_upf_deadline_campaign_v1
cd tas_upf_deadline_campaign_v1
unzip /path/to/tas_upf_deadline_campaign_v1.zip
chmod +x *.py *.sh
```

TRex server (as before):
```bash
cd /opt/trex-core/scripts
sudo ./t-rex-64 -i --stl --no-ofed-check
```

Preflight:
```bash
cd ~/tas_upf_deadline_campaign_v1
export UPF_METRICS_URL=http://127.0.0.1:8080/metrics
python3 campaign_runner.py check
python3 campaign_runner.py list
```

Run via nohup:
```bash
cd ~/tas_upf_deadline_campaign_v1
export UPF_METRICS_URL=http://127.0.0.1:8080/metrics
LOG="$HOME/tas_upf_deadline_campaign_v1/nohup_deadline_$(date +%Y%m%d_%H%M%S).log"
nohup ./run_deadline_campaign.sh > "$LOG" 2>&1 < /dev/null &
echo $! > deadline_campaign.pid
echo "PID: $(cat deadline_campaign.pid)"
echo "LOG: $LOG"
```

Monitor:
```bash
./monitor_deadline.sh
tail -f ~/tas_upf_deadline_campaign_v1/nohup_deadline_*.log
```

Interpretation: DMR=0 supports an empirical hard-RT claim only for the explicitly tested operating region; DMR>0 identifies the measured schedulability boundary. E2E latency remains recorded, but the hard deadline is scheduler-local because the WAN path baseline is outside TAS control.
