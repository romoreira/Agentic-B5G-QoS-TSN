# Roadmap: SliceTAS — Time-Aware Shaper com Ring em Core Dedicado no BESS-UPF

Roadmap de implementação **verificado contra o código-fonte real** dos repositórios
`omec-project/bess` e `omec-project/upf` (clonados e inspecionados). Aponta os arquivos
a mudar, as mudanças concretas, como compilar, e um teste de alcançabilidade incremental
com TRex. Objetivo final: slices com **deadlines prometidos diferentes** e comparação
**UPF-enhanced-TSN vs UPF-básico (BESS sem gating)**.

---

## 0. Descobertas que mudam tudo (confirmadas no source real)

```text
[1] BESS tem MECANISMO DE PLUGIN OUT-OF-TREE.
    - bess/sample_plugin/ + './build.py --plugin <dir>' (bess/sample_plugin/README.md).
    - bess/env/Dockerfile JÁ faz auto-discovery: move sample_plugin p/ plugins/, e
      'find plugins/ -type d' → adiciona --plugin p/ cada um (linhas 38-45 do env/Dockerfile).
    → CONSEQUÊNCIA: o SliceTAS é um DIRETÓRIO DE PLUGIN. NÃO se toca no core do BESS.
      Basta colocar o plugin em plugins/ e ele é compilado. ENORME redução de risco.

[2] O TEMPLATE DO RING JÁ EXISTE no source: core/modules/source.cc.
    - Source::RunTask aloca pacotes e retorna {.block=false} → o scheduler chama de novo
      IMEDIATAMENTE → transmissão contínua. É exatamente o "ring sempre ativo".
    - Queue::RunTask, ao contrário, retorna {.block=true} quando vazio (cede a vez).
    → SliceTAS = Queue (enfileira no ProcessBatch) + Source (RunTask NUNCA bloqueia:
      emite pkt real, ou best-effort, ou DUMMY). block=false sempre = ring.

[3] task_result = { bool block; uint32_t packets; uint64_t bits; }  (core/task.h:43).
    → para o ring: block=false sempre.

[4] Leitura de metadata 'qfi' é padrão (core/modules/qos.cc): AddMetadataAttr(name, size,
    kRead) no Init, depos get_attr no ProcessBatch. 'qfi' tem num_bytes=1 (up4.bess:175).

[5] Core dedicado: up4.bess (linhas 89-99) já faz add_worker(wid, core) p/ range(workers),
    e ports.py atribui leaves ao worker 0. attach_task(wid=1) põe o ring sozinho no worker 1.
    set_process_affinity_all(nonworkers) já isola os cores de não-worker.

[6] Build real: upf/Dockerfile usa imagem PRÉ-BUILDADA ghcr.io/omec-project/bess_build e
    copia /opt/bess + /bin/bessd. O bessd é compilado DENTRO do bess_build (bess/env/Dockerfile).
    → p/ injetar o plugin, rebuildar a IMAGEM bess_build com o plugin, OU buildar bessd
      localmente com ./build.py --plugin e empacotar. (procedimento em §4)
```

---

## 1. Arquivos a CRIAR (o plugin — não se toca no core do BESS)

Espelhando `bess/sample_plugin/` exatamente:

```text
bess/plugins/slice_tas/                         ← novo diretório de plugin
├── modules/
│   ├── slice_tas.h          [CRIAR] classe; filas por fluxo (llring); GCL; relógio-por-bytes
│   └── slice_tas.cc         [CRIAR] Init/ProcessBatch/RunTask/Commands
├── protobuf/
│   └── slice_tas_msg.proto  [CRIAR] SliceTASArg (gcl, qfi_map, dummy, slot/period)
└── bessctl_conf/
    └── slice_tas.bess       [CRIAR] (opcional) teste isolado do módulo
```

Conteúdo textual de cada arquivo (especificação, não código final):

### `protobuf/slice_tas_msg.proto`
```text
package slicetas.pb;
message SliceTASArg {
  message Flow {                  // um por fluxo crítico
    uint32 qfi        = 1;        // chave de classificação (metadata 'qfi', 1 byte)
    uint64 period_ns  = 2;        // período do fluxo
    uint64 deadline_ns= 3;        // deadline prometido
    uint64 window_ns  = 4;        // largura da janela reservada na GCL
    uint64 offset_ns  = 5;        // início da janela no hiperperíodo
  }
  repeated Flow flows = 1;
  uint64 hyperperiod_ns = 2;      // = MMC dos period_ns
  uint64 slot_ns        = 3;      // granularidade do "tick" do relógio-por-bytes
  bytes  dummy_template = 4;      // pacote dummy MARCADO (EtherType/IP buraco-negro)
  uint32 queue_size     = 5;      // slots por fila (llring)
}
message SliceTASCommandSetGCLArg { repeated SliceTASArg.Flow flows = 1; uint64 hyperperiod_ns = 2; }
message SliceTASCommandGetStatsArg {}
```

### `modules/slice_tas.h`
```text
- #include "module.h", "pb/slice_tas_msg.pb.h", "../kmod/llring.h"  (ver queue.h)
- class SliceTAS final : public Module {
    is_task_ = true; propagate_workers_ = false;        // como Queue (queue.h)
    max_allowed_workers_ = Worker::kMaxWorkers;
    Init(const slicetas::pb::SliceTASArg&);
    ProcessBatch(...) override;     // enfileira por qfi
    RunTask(...) override;          // ring: sempre emite (real/BE/dummy), block=false
    Commands cmds;                  // set_gcl, get_stats
  private:
    struct llring* q_[MAX_FLOWS];   // uma fila por fluxo (padrão llring de queue.cc)
    struct llring* q_be_;           // best-effort
    int qfi_attr_id_;               // AddMetadataAttr("qfi", 1, kRead)
    GCL gcl_;                       // janelas {flow, offset, width}
    uint64_t tx_bytes_;             // relógio-por-bytes (EPHC): "now" = f(tx_bytes_)
    Packet* dummy_proto_;           // template do dummy marcado
  }
```

### `modules/slice_tas.cc` (lógica textual)
```text
Init():
  - AddMetadataAttr("qfi", 1, kRead) → qfi_attr_id_   (padrão qos.cc)
  - alocar llring por fluxo + best-effort              (padrão queue.cc Resize)
  - montar GCL a partir de arg.flows (offset/window) e hyperperiod
  - preparar dummy_proto_ a partir de arg.dummy_template

ProcessBatch(ctx, batch):                              // enfileira, não emite
  - para cada pkt: ler qfi = get_attr<uint8_t>(this, qfi_attr_id_, pkt)
  - escolher fila pelo qfi (crítico) ou best-effort
  - llring_mp_enqueue_burst na fila escolhida (padrão queue.cc ProcessBatch)
  - drop se cheia (Packet::Free)

RunTask(ctx, batch, *):                                // RING — NUNCA bloqueia
  - now = tx_bytes_ * 8 / line_rate   (ou contador de pkt * slot_ns)  ← relógio-por-bytes
  - flow = gcl_.flow_at(now % hyperperiod)
  - tentar dequeue da fila[flow] (EDF: a de menor deadline elegível)
  - senão, se janela livre: dequeue best-effort
  - senão: clonar dummy_proto_ → batch         ← mantém o ring cheio
  - RunNextModule(ctx, batch)
  - tx_bytes_ += bytes_emitidos
  - return {.block=false, .packets=cnt, .bits=...}   ← block=false SEMPRE (vs Queue)

Commands: set_gcl (reconfig online), get_stats (deadline-miss por fluxo).
```

### `bessctl_conf/slice_tas.bess` (teste isolado, opcional)
```text
- Source → SliceTAS → Measure → Sink, p/ validar o módulo fora do UPF antes de integrar.
```

---

## 2. Arquivos a MODIFICAR no UPF

```text
[A] upf/conf/upf.jsonc
    - "workers": 1   →   "workers": 2        // 2º core p/ o ring (há cores sobrando)
    - (opcional) reduzir o teto de capacidade do experimento aqui ou via slice_rate_limit_config
      p/ limitar o egress artificialmente (NÃO usar 25 Gbps).

[B] upf/conf/up4.bess   (seção do egress uplink)
    ANTES:
      executeFAR:farForwardUAction -> ports[parser.core_ifname].rtr
    DEPOIS:
      executeFAR:farForwardUAction \
          -> sliceTAS::SliceTAS(flows=[...], hyperperiod_ns=..., slot_ns=..., \
                                dummy_template=..., queue_size=...) \
          -> ports[parser.core_ifname].rtr
      sliceTAS.attach_task(wid=1)            // ring sozinho no worker 1 (core dedicado)
    → as flows mapeiam qfi→(period,deadline,window,offset); preencher conforme os slices.

[C] upf/Dockerfile  (estágio bess-build)
    - hoje copia de ghcr.io/omec-project/bess_build pré-buildada.
    - p/ incluir o plugin: rebuildar a bess_build COM o plugin (ver §4), ou trocar a base
      'FROM ghcr.io/omec-project/bess_build:...' por uma imagem própria que contenha o plugin.

[D] (1º hop receptor) regra de DROP do dummy
    - no host receptor (TRex) ou num módulo de saída: descartar o dummy por match
      (EtherType reservado / IP buraco-negro do dummy_template). NÃO corromper CRC.
```

> Nada no **core** do BESS é modificado. Só: criar o diretório de plugin (§1) e editar
> 3 arquivos do UPF (jsonc, up4.bess, Dockerfile) + a regra de drop do dummy.

---

## 3. Por que o ring funciona aqui (mecânica confirmada)

```text
- Worker 1 em core dedicado roda um round-robin de UM membro: o SliceTAS.
- RunTask retorna block=false sempre (como Source) → scheduler rechama imediatamente.
- RunTask sempre tem o que emitir (real/BE/dummy) → egress nunca ocioso → cadência contínua.
- O relógio-por-bytes (tx_bytes_) é a base de tempo (EPHC), independente de PTP.
- NÃO se cria thread/loop manual: o loop de polling do worker do BESS já É o ring.
- Isolar o core no GRUB da VM (isolcpus/nohz_full/rcu_nocbs) p/ a cadência não levar
  timer tick/IRQ. (set_process_affinity_all já tira não-workers; isolcpus completa.)
```

---

## 4. Como compilar

### 4.1 Opção rápida de validação do MÓDULO (sem Docker, na máquina de build)
```bash
git clone https://github.com/omec-project/bess.git && cd bess
# criar plugins/slice_tas/{modules,protobuf,bessctl_conf} (§1)
./build.py --plugin plugins/slice_tas        # compila bessd com o plugin
# teste isolado do módulo (Source->SliceTAS->Measure->Sink):
./bessctl/bessctl run plugins/slice_tas/bessctl_conf/slice_tas
```

### 4.2 Build da imagem para rodar no UPF (caminho oficial)
```bash
git clone https://github.com/omec-project/upf.git && cd upf
git clone https://github.com/omec-project/bess.git
# colocar o plugin dentro do bess local:
mkdir -p bess/plugins && cp -r <slice_tas> bess/plugins/slice_tas
# bess/env/Dockerfile JÁ faz auto-discovery de plugins/ (move sample_plugin, find plugins/).
#  → garantir que slice_tas está em bess/plugins/ ANTES do build do bess_build.
# rebuildar a bess_build com o plugin OU apontar o Dockerfile do upf p/ um bess_build próprio.
# então:
DOCKER_TARGETS=bess make docker-build         # gera upf-bess com o SliceTAS embutido
# trocar a imagem do container 'bess' no compose/run pela nova.
```

> Detalhe confirmado: o `upf/Dockerfile` copia de `bess_build` pré-buildada (linhas 44-46),
> e o `bess/env/Dockerfile` é quem roda `./build.py bess --plugin ...` por auto-discovery
> (linhas 38-45). Então o plugin precisa estar presente quando a `bess_build` é construída.

---

## 5. Snapshot e rollback (antes de qualquer troca)
```bash
sudo docker commit bess bess:pre-slicetas
sudo docker exec bess cat /opt/bess/bessctl/conf/up4.bess  > up4.bess.orig
sudo docker exec bess cat /opt/bess/bessctl/conf/upf.jsonc > upf.jsonc.orig
# rollback: docker cp up4.bess.orig ... && bessctl run file ...; ou subir bess:pre-slicetas
```

---

## 6. Teste incremental com TRex (alcançabilidade → determinismo)

A cada degrau, só avança se o anterior passou. Começa por ALCANÇABILIDADE.

```text
DEGRAU 1 — Alcançabilidade com módulo PASSTHROUGH
  - SliceTAS compilado mas RunTask só repassa (sem fila/gate/dummy). attach_task(wid=1).
  - Inserir no up4.bess. workers=2.
  - TRex: 1 fluxo GTP-U simples (reusar run_trex_dynamic_4slice.py com 1 slice).
  - PASSA se: pacotes do TRex chegam no N6 (contador enp8s0np0 TX sobe; receptor recebe),
    throughput == baseline, 0 drops inesperados, worker 1 aparece em 'bessctl show tc'.
  - Comandos:
      sudo docker exec bess bessctl show pipeline | head
      sudo docker exec bess bessctl show module sliceTAS
      sudo docker exec bess bessctl show tc          # sliceTAS sozinho no worker 1
      sudo docker exec bess bessctl show port        # TX em enp8s0np0Fast

DEGRAU 2 — Classificação por qfi
  - RunTask ainda repassa, mas ProcessBatch enfileira por qfi e conta por fila.
  - TRex: 4 fluxos com qfi distintos.
  - PASSA se: contador por fila == ofertado por fluxo (cross-check por IP interno no RX).

DEGRAU 3 — Ring (sempre emite, dummy quando vazio)
  - RunTask emite real/BE/dummy; block=false sempre. Drop do dummy no 1º hop.
  - PASSA se: egress contínuo; dummies não vazam além do 1º hop; inter-departure estável.

DEGRAU 4 — Gate temporal (GCL com deadlines diferentes)
  - flows com period/deadline/window/offset distintos; hyperperiod = MMC.
  - TRex: fluxos PERIÓDICOS (pkt a cada Ti) + timestamp no payload; medir no RX por fluxo.
  - PASSA se: cada fluxo crítico cumpre seu deadline sob contenção.

DEGRAU 5 — Comparação final: ENHANCED vs BÁSICO
  - Rodar o MESMO tráfego periódico multi-deadline em duas pipelines:
      (a) UPF básico  = bess:pre-slicetas (sem SliceTAS, só policing).
      (b) UPF enhanced= imagem com SliceTAS (ring + gate).
  - Métrica por fluxo (NO RECEPTOR, IP interno + HW timestamp PHC 1):
      deadline-miss ratio, PDV, jitter inter-chegada, sob burst.
  - RESULTADO-TÍTULO: com múltiplos deadlines distintos, o básico não honra todos;
    o enhanced honra. Prova que timing ≠ taxa/prioridade no egress do UPF.
```

### Medição por fluxo (decisão já tomada)
```text
- NÃO usar PG ID do TRex (perde no decap). NÃO usar Measure interno do BESS (agrega por pacote).
- Gerador coloca timestamp NO PAYLOAD; receptor identifica fluxo por IP interno (10.250.0.x)
  e mede latência/jitter; enp8s0np0 no host TRex tem PTP HW Clock (PHC 1) p/ HW timestamp.
- Egress limitado artificialmente p/ o gargalo aparecer (não 25 Gbps).
```

---

## 7. Riscos (confirmados no source)

```text
R1  Plugin precisa estar em bess/plugins/ ANTES de buildar a bess_build (auto-discovery no
    env/Dockerfile). Se buildar a bess_build sem o plugin, o bessd não tem o módulo.
R2  RunTask block=false sempre consome 100% do core dedicado (esperado; é o ring).
    Por isso worker 1 isolado (attach_task wid=1 + isolcpus no GRUB).
R3  attach_task no worker errado → ring divide core. Verificar em 'show tc' que worker 1
    tem SÓ o sliceTAS; worker 0 mantém os 3 leaves originais.
R4  Granularidade do gate = quão rápido o RunTask cicla no core dedicado. Sem outros leaves
    e com isolcpus, cicla contínuo; o relógio-por-bytes dá o "now".
R5  Dummy no N6 → 1º hop dropa por match (EtherType/IP do dummy). NÃO corromper CRC (FCS HW mlx5).
R6  Versão do bess deve casar com a da imagem (2.4.x). Buildar a partir do mesmo tag.
R7  Conjunto de fluxos infeasível (GCL sem solução) → reportar fronteira, não é bug.
R8  hwcksum=false → ao usar HW timestamp no RX, validar que não conflita com checksum em SW.
```

---

## 8. Próximos passos (ordem de execução)

```text
1. Escrever o plugin slice_tas (3 arquivos), espelhando sample_plugin + source.cc (ring)
   + queue.cc (filas) + qos.cc (leitura de qfi). Validar com ./build.py --plugin (§4.1)
   e o .bess isolado (Source->SliceTAS->Measure->Sink).
2. DEGRAU 1: passthrough no UPF (workers=2 + attach_task wid=1) → alcançabilidade TRex.
3. Subir degraus 2→4 conforme cada um passa.
4. Preparar isolcpus/nohz_full no GRUB da VM (core do worker 1).
5. Reescrever o gerador TRex p/ periódico + timestamp no payload; medição por fluxo no RX.
6. DEGRAU 5: comparação enhanced (SliceTAS) vs básico (bess:pre-slicetas), multi-deadline.
```

---

## 9. TL;DR

```text
- SliceTAS é um PLUGIN out-of-tree (bess/plugins/slice_tas) → core do BESS intocado. (CONFIRMADO)
- Ring = Queue(enfileira) + Source(RunTask block=false sempre, dummy quando vazio). (CONFIRMADO no source)
- Core dedicado: workers=2 + sliceTAS.attach_task(wid=1) + isolcpus no GRUB.
- Classe por 'qfi' (1 byte, escrito por appQERLookup; lido via AddMetadataAttr/get_attr).
- Inserir em up4.bess: executeFAR:farForwardUAction -> sliceTAS -> .rtr.
- Build: ./build.py --plugin (local) ou bess_build com plugins/ + make docker-build (imagem).
- Teste incremental TRex: alcançabilidade (passthrough) → qfi → ring → gate → comparação.
- Comparação final: enhanced (ring+gate) vs básico (bess:pre-slicetas), slices c/ deadlines diferentes.
- Medição por fluxo no RECEPTOR (IP interno + HW timestamp). Egress limitado. Dummy dropado no 1º hop.
```
