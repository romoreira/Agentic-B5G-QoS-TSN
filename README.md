# SliceTAS no UPF: Time-Aware Shaper com Ring de Cadência em Core Dedicado

Plano de engenharia para um **módulo C++ de gating temporal (estilo TAS / 802.1Qbv) no egress N6 do BESS-UPF (`omec-project/upf` + `omec-project/bess`)**, com um **ring de cadência contínua em core dedicado** (estilo KeepON: base de tempo derivada da transmissão, não de PTP), protegendo **múltiplos fluxos críticos com deadlines distintos** sob contenção. Documento de trabalho — **visitar os códigos antes de codar**.

> **Decisões do autor (fixas):**
> 1. **Usar ring** (cadência contínua) por design — não como resultado de medição.
> 2. **Core dedicado** para o RunTask do ring (estilo KeepON). Há cores sobrando na VM.
> 3. Egress **limitado artificialmente** (não 25 Gbps).
> 4. Módulo em **C++** via rebuild da imagem (fluxo oficial do developer-guide).

---

## 0. Como o "ring sempre ativo" funciona no BESS (esclarecimento importante)

```text
"Usando ring, a task fica sempre ativa" → SIM, mas a mecânica no BESS é esta:

- NÃO se cria thread própria nem loop while(1) dentro do módulo. Isso brigaria com o
  scheduler do BESS e está errado.
- Um módulo com RunTask anexado a um worker já roda em MODO POLLING: o scheduler chama
  RunTask repetidamente. A "atividade contínua" vem de DUAS coisas:
    (a) o módulo ser o ÚNICO leaf de um worker em CORE DEDICADO → round-robin com 1 membro
        → RunTask é chamado de volta imediatamente, sem dividir vez com outros tasks;
    (b) o RunTask SEMPRE emitir trabalho: pacote real quando há; DUMMY quando não há
        → o egress nunca fica ocioso → cadência contínua = o "ring".

→ Isso é mais limpo que o KeepON: lá precisaram criar kthread no driver; aqui o loop de
  polling já é dado pelo BESS. Você só garante (a) core dedicado e (b) sempre emitir.
```

---

## 1. Como dedicar o core ao ring (3 passos concretos)

Hoje: `upf.jsonc` tem `"workers": 1`; `up4.bess` faz `add_worker` por worker; os 3 leaves
(enp7s0np0Q0FastPI, enp8s0np0Q0FastPI, pfcpPI) dividem 1 core em round-robin.

```text
PASSO 1 — Subir workers para 2 (há cores sobrando):
  upf.jsonc:  "workers": 2
  → up4.bess já roda  add_worker(wid, core=...)  no loop range(workers);
    o worker 1 nasce num segundo core.

PASSO 2 — Anexar o RunTask do SliceTAS SOZINHO ao worker 1:
  no up4.bess, após instanciar sliceTAS:
     sliceTAS.attach_task(wid=1)
  → worker 1 vira um round-robin de UM membro só: o ring. Roda contínuo, sem dividir vez.
  → os 3 leaves originais continuam no worker 0 (não tocar).

PASSO 3 — Isolar o core no HOST (p/ cadência limpa estilo KeepON):
  - GRUB da VM: isolcpus=<core>  nohz_full=<core>  rcu_nocbs=<core>  irqaffinity=<outros>
  - escolher o <core> como o mesmo que o add_worker(wid=1) usa (afinidade casada).
  → sem isto, o timer tick/IRQ do kernel ainda interrompe o core e injeta micro-jitter.
  → o KeepON desabilita explicitamente IRQ e timer tick no core dedicado. Mesmo princípio.
```

> Passos 1–2 fazem o ring "sempre ativo". Passo 3 é o que dá cadência sub-jitter de verdade.
> Sem o passo 3 o ring funciona, mas herda interrupções do kernel no core.

---

## 2. Terminologia e baseline

```text
Classe por requisito temporal (sem tiers comerciais):
  - Fluxo CRÍTICO : período + deadline. VÁRIOS, deadlines DIFERENTES. Gating protege cada um.
  - CONCORRENTE / BEST-EFFORT : sem deadline. Capacidade residual.

Baseline ("BESS com TSN e sem"):
  - SEM gating : pipeline atual (só policing por taxa). Egress imediato.
  - COM gating : pipeline + SliceTAS (ring + gate temporal por fluxo).
Comparação: deadline-miss/PDV por fluxo crítico, sob burst.
```

---

## 3. Fatos confirmados (dumps da VM + upstream)

```text
BUILD
- Repo: github.com/omec-project/upf (Dockerfile/Makefile) + github.com/omec-project/bess (source C++).
- Imagem rodando: upf-bess:2.4.2-dev-mlx5 (só-binário → não compila in-container).
- C++ viável via fluxo OFICIAL (developer-guide): clonar bess local, COPY bess/ no Dockerfile,
  adicionar slice_tas.{cc,h} + entrada em protobuf/module_msg.proto, make docker-build.

PIPELINE / INSERÇÃO
- mode="dpdk", workers=1 (→ subir p/ 2), hwcksum=false.
- Egress N6: executeFAR:farForwardUAction -> enp8s0np0Merge -> SrcEther -> Measure
             -> QSplit -> QueueOut -> PMDPort(N6).
- Inserção: logo após executeFAR:farForwardUAction, antes de enp8s0np0Merge.

CLASSIFICAÇÃO
- 'qfi' escrito por appQERLookup::Qos → metadata no ponto de inserção. Chave do fluxo.
- IP interno do UE (10.250.0.x) sobrevive ao decap → identificador no RECEPTOR + cross-check.

SCHEDULING
- show tc: worker 0 = round_robin entre 3 leaves, 1 core. → ring vai no worker 1 (core dedicado).

MEDIÇÃO (por fluxo, NO RECEPTOR)
- Measure interno agrega por pacote, NÃO por fluxo (autor validou). Só sanity-check agregado.
- Métrica por fluxo: host TRex, por IP interno + timestamp NO PAYLOAD. enp8s0np0 tem PHC 1 (HW timestamp).

CAPACIDADE
- 25 GbE; egress limitado artificialmente (teto baixo) p/ o gargalo aparecer.
```

---

## 4. Arquitetura do módulo SliceTAS (C++, com ring em core dedicado)

```text
        executeFAR:farForwardUAction
                  │
                  ▼  (ProcessBatch — roda no contexto de quem entrega o pacote)
        ┌──────────────────────── SliceTAS (módulo C++) ───────────────────────┐
        │ ProcessBatch():  classifica por 'qfi' → fila[fluxo]                    │
        │                  críticas em EDF (por deadline); best-effort em FIFO    │
        │                                                                       │
        │ RunTask():  (worker 1, CORE DEDICADO — chamado em loop contínuo)        │
        │   now  = base_de_tempo()           # contador de bytes/pkt TX (EPHC)    │
        │   flow = GCL.fluxo_da_janela(now)  # hiperperíodo = MMC dos períodos    │
        │   se fila[flow] tem pkt elegível:  emite pkt crítico                    │
        │   senão, janela livre:             emite best-effort se houver          │
        │   senão:                           emite DUMMY marcado  ← ring sempre ativo │
        └───────────────────────────────────┬────────────────────────────────────┘
                                             ▼
              enp8s0np0Merge → SrcEther → Measure → QSplit → QueueOut → PMDPort → N6
                                             │
                            (1º hop controlado descarta DUMMY por match — sem corromper CRC)
```

Três arquivos do módulo (confirmar nomes ao ler o `queue`):
```text
- core/modules/slice_tas.h   : classe; filas; GCL; contador-relógio; flag de dummy
- core/modules/slice_tas.cc  : ProcessBatch (enfileira), RunTask (drena/ring), comandos de config
- protobuf/module_msg.proto  : SliceTASArg (gcl, qfi_map, dummy_template, slot/period)
```

Mapeamento KeepON → SliceTAS:
```text
kthread em core isolado       → worker 1 do BESS em core dedicado (isolcpus/nohz_full)
CP-PMD (link sempre cheio)    → RunTask sempre emite (dummy quando não há dado) = ring
EPHC (relógio por contagem)   → contador de bytes/pkt TX no RunTask
Scheduled insertion (slot)    → GCL abre janela do fluxo crítico Ci
Ring partitioning             → filas por fluxo crítico + best-effort
Dummy morre no 1º switch CRC  → dummy marcado morre no 1º hop por match (sem corromper CRC)
```

---

## 5. Códigos a VISITAR antes de codar

```text
[ ] bess/core/modules/queue.cc / queue.h   → molde de módulo com buffer + RunTask.
[ ] bess/core/modules/qos.cc (ou wildcard_match.cc) → como ler 'qfi' e classificar por campo.
[ ] bess/protobuf/module_msg.proto         → como declarar SliceTASArg.
[ ] bess/core/scheduler.* / traffic_class.* + doc de add_worker/attach_task
                                            → como anexar RunTask a um worker específico (wid=1).
[ ] upf/Dockerfile + Makefile + docs/developer-guide.md → rebuild com bess local.
[ ] upf/conf/up4.bess + conf/upf.jsonc (já vistos)      → onde inserir e como subir workers=2.
```

Puxar o source (máquina de build, não no container):
```bash
git clone https://github.com/omec-project/upf.git && cd upf
git clone https://github.com/omec-project/bess.git
grep -n "BESS_COMMIT\|bess.git\|COPY bess" Dockerfile   # casar versão com a imagem 2.4.2
```

---

## 6. Inserção incremental (cada etapa funcional e reversível)

```text
Etapa T  Gerador periódico multi-fluxo + medição no receptor (independe do BESS):
         TRex periódico (pkt a cada Ti) + best-effort; timestamp NO PAYLOAD; fluxo por IP interno;
         medir no RX por payload/HW timestamp (PHC 1). Egress limitado. NÃO PG ID, NÃO Measure interno.

Etapa 0  Baseline SEM gating: deadline-miss/PDV por fluxo na pipeline atual. (motivação)

Etapa 1  workers=2 + módulo PASSTHROUGH no worker 1 (sem lógica), só p/ validar build/inserção/afinidade.
         Verificar: carrega, throughput == baseline, 0 drops, worker 1 ativo no core dedicado.

Etapa 2  Classificação por 'qfi' + filas por fluxo (sem gate). Contador por fila == ofertado.

Etapa 3  RING: RunTask sempre emite (dummy quando vazio). Drop do dummy no 1º hop por match.
         Verificar cadência contínua no core dedicado (inter-departure estável).

Etapa 4  GATE temporal (GCL, hiperperíodo = MMC). Emite o fluxo da janela. ← RESULTADO-TÍTULO
         deadline-miss/PDV por fluxo: COM gating vs SEM, e vs prioridade.

Etapa 5  GCL reconfigurável online (bessctl); opcional amarrar a PFCP.
```

---

## 7. Build e deploy (rebuild via Dockerfile)

```bash
# Snapshot / rollback
sudo docker commit bess bess:pre-slicetas
sudo docker exec bess cat /opt/bess/bessctl/conf/up4.bess  > up4.bess.orig
sudo docker exec bess cat /opt/bess/bessctl/conf/upf.jsonc > upf.jsonc.orig

# Source + módulo
git clone https://github.com/omec-project/upf.git && cd upf
git clone https://github.com/omec-project/bess.git
# add core/modules/slice_tas.{cc,h} + entrada em protobuf/module_msg.proto no bess local
# editar Dockerfile: 'git clone .../bess' → 'COPY bess/ .'  (ver developer-guide)

# Build + troca da imagem
DOCKER_TARGETS=bess make docker-build
# trocar imagem do container 'bess' no compose/run e subir
```

Editar a config (workers + inserção + afinidade do ring):
```python
# upf.jsonc:  "workers": 2

# up4.bess (egress UL):
# ANTES: executeFAR:farForwardUAction -> ports[parser.core_ifname].rtr
# DEPOIS:
executeFAR:farForwardUAction \
    -> sliceTAS::SliceTAS() \
    -> ports[parser.core_ifname].rtr
sliceTAS.attach_task(wid=1)   # ring sozinho no worker 1 (core dedicado)
```

Isolar o core no host (GRUB da VM), casando com o core do worker 1:
```text
isolcpus=<core>  nohz_full=<core>  rcu_nocbs=<core>  irqaffinity=<demais cores>
```

Validação:
```bash
sudo docker exec bess bessctl show pipeline | head -40
sudo docker exec bess bessctl show tc            # confirmar sliceTAS sozinho no worker 1
sudo docker exec bess bessctl show module sliceTAS
sudo docker exec bess bessctl show module sliceTAS | grep -i drop
# medição por fluxo: no host TRex (receptor), IP interno + payload/HW timestamp.
```

Rollback:
```bash
sudo docker cp up4.bess.orig bess:/opt/bess/bessctl/conf/up4.bess
sudo docker exec bess bessctl run file /opt/bess/bessctl/conf/up4.bess
# ou: sudo docker stop bess && sudo docker run ... bess:pre-slicetas
```

---

## 8. Riscos técnicos

```text
R1  Ring no worker 1 sem isolcpus → timer tick/IRQ do kernel injeta micro-jitter no core.
    Mitigação: Passo 3 (isolcpus/nohz_full/rcu_nocbs/irqaffinity no GRUB), core casado com add_worker.
R2  attach_task no worker errado → ring divide core com outros leaves (perde a vantagem).
    Verificar em show tc que worker 1 tem SÓ o sliceTAS.
R3  RunTask sempre emitindo → consome 100% do core dedicado (esperado; é o preço do ring).
    Por isso o core é dedicado e isolado; não competir com a pipeline (worker 0).
R4  Imagem só-binário → C++ via rebuild (Dockerfile→bess local), não in-container. CONFIRMADO.
R5  Measure interno agrega por pacote → medir por fluxo no receptor (IP interno + payload/HW ts).
R6  PG ID se perde no decap → usar IP interno (10.250.0.x), nunca PG ID no RX.
R7  Dummy no N6 → 1º hop controlado dropa por match; NÃO corromper CRC (risco FCS em HW mlx5).
R8  25 GbE → limitar egress artificialmente.
R9  Versão bess ≠ imagem → casar BESS_COMMIT/tag com 2.4.2 antes do rebuild.
R10 Conjunto de fluxos infeasível (GCL sem solução) → reportar fronteira, não é bug.
```

---

## 9. Próximo passo imediato

```text
1. Me enviar do bess (versão ~2.4.2):
     core/modules/queue.cc, queue.h   e   protobuf/module_msg.proto
   + a doc/uso de add_worker / attach_task (ou core/scheduler.*).
   → eu gero o esqueleto do SliceTAS (3 arquivos) com RunTask de ring + GCL,
     e o diff do up4.bess com attach_task(wid=1).
2. Em paralelo (independe do módulo):
   - Etapa T: gerador TRex periódico + timestamp no payload + medição no receptor.
   - Etapa 0: baseline SEM gating.
   - Preparar o isolamento de core no GRUB da VM (Passo 3).
```

---

## 10. TL;DR

```text
- Ring por design (decisão fixa), em CORE DEDICADO (estilo KeepON). VM tem cores sobrando.
- "Sempre ativa" no BESS = módulo é o ÚNICO leaf de um worker dedicado + RunTask sempre emite
  (dummy quando vazio). NÃO criar thread/loop manual — o polling do BESS já dá isso.
- 3 passos p/ core dedicado: workers=2 → attach_task(wid=1) → isolcpus no GRUB.
- Inserção: executeFAR:farForwardUAction -> [SliceTAS] -> .rtr; classe por 'qfi'. (CONFIRMADO)
- C++ via rebuild (bess local + Dockerfile COPY). Medição por fluxo no receptor. Egress limitado.
- Visitar antes: queue.cc/.h, module_msg.proto, scheduler/attach_task, Dockerfile.
```
