# SliceTAS no UPF: Time-Aware Shaper com Base de Tempo por Cadência de Egress

Plano de engenharia para um **módulo C++ de gating temporal (estilo TAS / 802.1Qbv) no egress N6 do BESS-UPF (`omec-project/upf` + `omec-project/bess`)**, protegendo **múltiplos fluxos críticos com deadlines distintos** sob contenção com tráfego concorrente/best-effort. Inspiração KeepON: cadência de egress como base de tempo, em vez de PTP. Documento de trabalho — **visitar todos os códigos antes de codar**.

> **Status:** caminho de build CONFIRMADO. A imagem rodando é só-binário, mas o módulo C++
> é viável pelo fluxo OFICIAL do projeto: rebuild da imagem com o `bess` local (documentado
> no developer-guide do `upf`). Não é in-container, é rebuild. Antes de codar, há uma
> PREMISSA a validar (jitter da cadência do RunTask) e códigos a visitar (§1, §2).

---

## ⚠️ PREMISSA CRÍTICA (validar ANTES de escrever C++)

```text
A precisão do gating é limitada pela cadência do RunTask do BESS.
CONFIRMADO (show tc, 2x): worker 0 = round_robin, 1 worker, 1 core, egress PMDPort puxado.

→ Um módulo C++ com GCL perfeita AINDA abre/fecha gates só quando o scheduler o acorda.
→ Se o jitter dessa cadência for >> menor deadline alvo, NEM o C++ salva sem o "anel",
  e talvez nem com ele.

OBRIGATÓRIO antes do código (Etapa 0):
  medir o jitter da cadência de egress no SEU hardware, com egress limitado artificialmente.
  - jitter << deadline  → projeto viável, talvez sem anel.
  - jitter ~ deadline   → precisa anel (saturação) p/ regularizar a cadência.
  - jitter >> deadline  → repensar (deadline maior, ou outra ancoragem de tempo).

Esta medição DECIDE a viabilidade. Vem ANTES de qualquer C++.
```

---

## Terminologia e baseline

Sem tiers comerciais. Classe por **requisito temporal**:
```text
- Fluxo CRÍTICO : período + deadline. VÁRIOS, com deadlines DIFERENTES. Gating protege cada um.
- CONCORRENTE / BEST-EFFORT : sem deadline. Capacidade residual.
```
Baseline (registrado pelo autor como "BESS com TSN e sem"):
```text
- SEM gating : pipeline atual (só policing por taxa via Qos). Egress imediato.
- COM gating : pipeline + módulo SliceTAS (gating temporal por fluxo no egress).
Comparação: deadline-miss/PDV por fluxo crítico, sob burst.
```

---

## 0. Fatos confirmados (dumps da VM + repositório upstream)

```text
BUILD  ← CORRIGIDO NESTA VERSÃO
- Repo datapath: github.com/omec-project/upf (Dockerfile, Makefile) + github.com/omec-project/bess (source C++).
- Imagem rodando: upf-bess:2.4.2-dev-mlx5 (só-binário; sem source no container → não compila in-container).
- C++ É VIÁVEL pelo fluxo OFICIAL (developer-guide do upf):
    1. clonar 'upf' e 'bess' lado a lado;
    2. adicionar slice_tas.{cc,h} em bess/core/modules/ + entrada em bess/protobuf/module_msg.proto;
    3. apontar Dockerfile do upf p/ bess LOCAL (trocar 'git clone' por 'COPY bess/ .');
    4. make docker-build → nova imagem upf-bess com o módulo.
- Estágio de build usa ghcr.io/omec-project/bess_build (toolchain completo). Rebuild leva minutos.

PIPELINE / INSERÇÃO
- mode="dpdk", workers=1, hwcksum=false.
- Egress N6 (uplink):
    executeFAR:farForwardUAction -> enp8s0np0Merge -> SrcEther -> enp8s0np0_measure(Measure)
      -> enp8s0np0QSplit -> enp8s0np0Q0FastPO(QueueOut) -> PMDPort(N6)
- Inserção do SliceTAS: logo após executeFAR:farForwardUAction, antes de enp8s0np0Merge.

CLASSIFICAÇÃO
- 'qfi' escrito por appQERLookup::Qos → metadata disponível no ponto de inserção. Chave do fluxo.
- IP interno do UE (10.250.0.x) sobrevive ao decap → identificador no RECEPTOR e cross-check.

SCHEDULING (limite do gate — ver PREMISSA)
- show tc: round_robin, 1 worker, 1 core. Egress PMDPort puxado por poll loop, sem timing fino.
- ports.py usa bess.add_tc(policy="rate_limit", resource="count", ...) no slow path → primitiva de TC existe.

MEDIÇÃO  ← por fluxo, NO RECEPTOR
- Measure interno do BESS AGREGA por pacote, NÃO por fluxo (autor já validou). Só sanity-check agregado.
- Métrica por fluxo = no host TRex: IP interno (10.250.0.x) + timestamp NO PAYLOAD.
  enp8s0np0 no host TRex tem PTP HW Clock (PHC 1, ethtool -T) → jitter por HW timestamp.

CAPACIDADE
- 25 GbE. DECISÃO DO AUTOR: limitar egress artificialmente (teto baixo), não usar 25 Gbps.
```

---

## 1. Códigos a VISITAR antes de codar (checklist de "ter certeza que vai dar certo")

Em ordem. Cada item responde uma pergunta que, se ficar aberta, quebra a implementação.

```text
[ ] bess/core/modules/queue.cc  e  queue.h
      Pergunta: qual a estrutura de um módulo com buffer + RunTask? (template do SliceTAS)
      → ProcessBatch (enfileira), RunTask (drena), Command*/proto (config). É o molde.

[ ] bess/core/modules/qos.cc  (ou wildcard_match.cc)
      Pergunta: como ler metadata 'qfi' e classificar por campo dentro de um módulo.

[ ] bess/protobuf/module_msg.proto
      Pergunta: como declarar os args do SliceTAS (GCL, mapping qfi→fluxo, params do anel).
      → toda config de módulo BESS passa por aqui.

[ ] bess/core/scheduler.* + bess/core/traffic_class.*  (e doc de add_tc / attach_task)
      Pergunta: com que granularidade/jitter o RunTask é chamado? (a PREMISSA acima)
      → define o menor deadline honrável. LER ANTES de prometer qualquer número.

[ ] upf/Dockerfile  +  upf/Makefile  +  upf/docs/developer-guide.md
      Pergunta: como apontar o build p/ o bess local e rodar make docker-build.
      → o developer-guide documenta o diff exato (git clone → COPY bess/).

[ ] upf/conf/up4.bess  (já visto)  +  conf/upf.jsonc  (já visto)
      Pergunta: onde exatamente inserir sliceTAS e qual o gate/atributo no ponto.

[ ] gerador TRex (run_trex_dynamic_4slice.py, traffic_model.py — já vistos)
      Pergunta: como migrar p/ periódico + timestamp no payload (Etapa T).
```

Comandos para puxar o source (na sua máquina de build, não no container):
```bash
git clone https://github.com/omec-project/upf.git
cd upf
git clone https://github.com/omec-project/bess.git
# casar a versão do bess com a da imagem (2.4.2). Conferir o BESS_COMMIT no Dockerfile:
grep -n "BESS_COMMIT\|bess.git\|COPY bess" Dockerfile
```

---

## 2. Arquitetura do módulo SliceTAS (C++)

```text
        executeFAR:farForwardUAction
                  │
                  ▼
        ┌──────────────────────── SliceTAS (módulo C++ novo) ───────────────────────┐
        │ ProcessBatch():                                                            │
        │   lê metadata 'qfi' → fila[fluxo]                                          │
        │   filas críticas ordenadas por deadline (EDF); best-effort em FIFO          │
        │                                                                            │
        │ RunTask():  (agendado pelo TC do BESS — ver PREMISSA)                       │
        │   now  = base_de_tempo()           # contador de bytes/pkt TX (EPHC-like)   │
        │   flow = GCL.fluxo_da_janela(now)  # hiperperíodo = MMC dos períodos        │
        │   se fila[flow] tem pkt elegível:  emite pkt crítico                        │
        │   senão, janela livre:             emite best-effort se houver              │
        │   senão (manter cadência):         emite DUMMY marcado  ← "anel"            │
        └───────────────────────────────────┬─────────────────────────────────────────┘
                                             ▼
              enp8s0np0Merge → SrcEther → Measure → QSplit → QueueOut → PMDPort → N6
                                             │
                            (1º hop controlado descarta DUMMY por match — sem corromper CRC)
```

Três arquivos por módulo BESS (confirmar nomes ao ler o `queue`):
```text
- core/modules/slice_tas.h   : classe, membros (filas, GCL, contador-relógio)
- core/modules/slice_tas.cc  : ProcessBatch, RunTask, comandos de config
- protobuf/module_msg.proto  : SliceTASArg (gcl, qfi_map, ring/dummy params)
```

Mapeamento KeepON → SliceTAS:
```text
CP-PMD satura link            → RunTask emite dummy p/ manter cadência (combate jitter do RR)
EPHC (relógio por contagem)   → contador de bytes/pkt TX no RunTask
Scheduled insertion (slot)    → GCL abre janela do fluxo crítico Ci
Ring partitioning             → filas por fluxo crítico + best-effort
Dummy morre no 1º switch CRC  → dummy marcado morre no 1º hop por match (sem corromper CRC)
```

---

## 3. Inserção incremental (cada etapa funcional e reversível)

### Etapa T — Gerador periódico + medição no receptor (PRÉ-REQUISITO, independe do BESS)
```text
- TRex: de STLTXCont(pps)+reload-1s → VÁRIOS fluxos PERIÓDICOS (pkt a cada Ti) + best-effort.
- Timestamp de TX NO PAYLOAD (sobrevive ao decap). Fluxo por IP interno (10.250.0.x).
- Medir NO RECEPTOR: payload-timestamp e/ou HW timestamp (enp8s0np0, PHC 1). NÃO PG ID, NÃO Measure interno.
- Egress limitado artificialmente (teto baixo). NÃO 25 Gbps.
```

### Etapa 0 — Baseline SEM gating + MEDIR JITTER DA CADÊNCIA (valida a PREMISSA)
```text
- Rodar Etapa T contra a pipeline atual. Medir deadline-miss/PDV por fluxo.
- CRÍTICO: medir o jitter da cadência de egress (inter-departure dos pacotes sob saturação).
  → este número decide se o gating C++ é viável e se o anel é necessário.
- Esperado: sob burst, críticos furam deadline mesmo com policing. (motivação)
```

### Etapa 1 — Módulo passthrough (valida build + inserção, sem lógica)
```text
- SliceTAS repassa o batch. Inserir antes de enp8s0np0Merge.
- Rebuild da imagem (Dockerfile→bess local), recarregar up4.bess.
- Verificar: carrega, throughput == baseline, 0 drops. Falha aqui = build/inserção, não lógica.
```

### Etapa 2 — Classificação + filas por fluxo (sem gate)
```text
- Classifica por 'qfi'. Contadores por fila. Emite imediato (FIFO/EDF por fila).
- Verificar: contadores por fluxo == ofertado por fluxo.
```

### Etapa 3 — Base de tempo + decisão sobre anel (usa o número da Etapa 0)
```text
- Contador de bytes/pkt → "now". Medir drift("now") sob carga, COM e SEM dummies.
- DECIDIR anel: se Etapa 0 mostrou jitter alto, ligar o anel e re-medir.
- Define o MENOR DEADLINE honrável de fato.
```

### Etapa 4 — Gate temporal multi-fluxo (o TAS) — RESULTADO-TÍTULO
```text
- GCL: hiperperíodo = MMC dos períodos; janela por fluxo crítico; EDF na fila.
- RunTask emite o fluxo da janela por "now".
- Medir deadline-miss/PDV POR FLUXO. Comparar COM vs SEM gating, e vs prioridade.
- Com múltiplos deadlines distintos: prioridade não honra todos; gating sim. ← TÍTULO
```

### Etapa 5 — Anel (se a Etapa 0/3 indicou) e GCL online
```text
- Dummy marcado quando nenhuma fila tem pkt elegível; drop no 1º hop por match.
- Medir overhead de banda vs ganho de estabilidade. Opcional se a base já era estável.
- GCL reconfigurável via comando de módulo (bessctl); opcional amarrar a PFCP.
```

---

## 4. Build e deploy (rebuild via Dockerfile — fluxo oficial)

### 4.1 Snapshot da imagem atual (rollback)
```bash
sudo docker commit bess bess:pre-slicetas
sudo docker exec bess cat /opt/bess/bessctl/conf/up4.bess  > up4.bess.orig
sudo docker exec bess cat /opt/bess/bessctl/conf/upf.jsonc > upf.jsonc.orig
```

### 4.2 Preparar o source (na máquina de build)
```bash
git clone https://github.com/omec-project/upf.git && cd upf
git clone https://github.com/omec-project/bess.git
grep -n "BESS_COMMIT\|bess.git\|COPY bess" Dockerfile   # casar versão com a imagem 2.4.2
# adicionar core/modules/slice_tas.{cc,h} + entrada em protobuf/module_msg.proto no bess local
# editar Dockerfile: trocar 'git clone .../bess.git' por 'COPY bess/ .'  (ver developer-guide)
```

### 4.3 Build e troca da imagem
```bash
DOCKER_TARGETS=bess make docker-build      # gera nova imagem upf-bess com o módulo
# trocar a imagem usada pelo container 'bess' no compose/run e subir
```

### 4.4 Inserir na pipeline (diff mínimo no up4.bess)
```python
# ANTES:
# executeFAR:farForwardUAction -> ports[parser.core_ifname].rtr
# DEPOIS (Etapa 1, passthrough):
executeFAR:farForwardUAction \
    -> sliceTAS::SliceTAS() \
    -> ports[parser.core_ifname].rtr
```

### 4.5 Validação por etapa
```bash
sudo docker exec bess bessctl show pipeline | head -40
sudo docker exec bess bessctl show module sliceTAS
sudo docker exec bess bessctl show module sliceTAS | grep -i drop
sudo docker exec bess bessctl show port
sudo docker exec bess bessctl show tc
# medição REAL por fluxo: no host TRex (receptor), por IP interno + payload/HW timestamp.
```

### 4.6 Rollback
```bash
sudo docker cp up4.bess.orig bess:/opt/bess/bessctl/conf/up4.bess
sudo docker exec bess bessctl run file /opt/bess/bessctl/conf/up4.bess
# ou rollback total da imagem:
sudo docker stop bess && sudo docker run ... bess:pre-slicetas
```

---

## 5. Critérios de sucesso por etapa

```text
T  gerador+medição → fluxos periódicos; medição por fluxo no RECEPTOR funcionando.
0  baseline+jitter → deadline-miss/PDV por fluxo; JITTER DA CADÊNCIA medido (valida PREMISSA).
1  passthrough     → throughput == baseline; 0 drops.
2  classific.      → contador por fila == ofertado por fluxo (via qfi).
3  base tempo      → drift("now") medido; decisão anel; menor deadline honrável.
4  gate (TAS)      → gating honra todos os deadlines sob burst; prioridade não.  ← TÍTULO
5  anel/GCL online → estabilidade + reconfiguração runtime.
```

Métrica-título:
```text
deadline-miss / PDV por fluxo crítico, sob burst:  SEM gating  vs  COM gating temporal.
Múltiplos deadlines distintos → prioridade/policing não honra todos; gating sim.
Prova que timing ≠ taxa/prioridade no egress do UPF.
```

---

## 6. Riscos técnicos (confirmados)

```text
R0  PREMISSA: jitter da cadência (RR, 1c/1w) limita o gate. CONFIRMADO (show tc).
    Mitigação: MEDIR na Etapa 0 antes de codar; anel se necessário. PODE inviabilizar deadlines curtos.
R1  Imagem só-binário → módulo C++ via rebuild (Dockerfile→bess local), não in-container. CONFIRMADO.
R2  Measure interno agrega por pacote, não por fluxo. CONFIRMADO. → medir no receptor por IP interno.
R3  PG ID se perde no decap → usar IP interno (10.250.0.x), nunca PG ID no RX.
R4  Tráfego contínuo-por-taxa sem deadline → Etapa T: fluxos periódicos.
R5  25 GbE → limitar egress artificialmente p/ o gargalo aparecer. (decisão do autor)
R6  Versão do bess ≠ da imagem → casar BESS_COMMIT/tag com a 2.4.2 antes do rebuild.
R7  Conjunto de fluxos infeasível (sem schedule) → reportar fronteira, não é bug.
R8  hwcksum=false → ao usar HW timestamp no RX, validar que não conflita com checksum em software.
R9  bess.ko / kernel module: builds antigos reclamam de insmod (issue #258). Em modo DPDK puro
    normalmente não bloqueia, mas conferir logs do bess após rebuild.
```

---

## 7. Próximo passo imediato

```text
1. VISITAR os códigos do §1 (queue.cc/.h, module_msg.proto, scheduler/traffic_class, Dockerfile).
   → me enviar queue.cc/.h e module_msg.proto: eu gero o esqueleto do SliceTAS (3 arquivos)
     e o diff do up4.bess, alinhados à versão 2.4.2.
2. Etapa T + Etapa 0 (independem do módulo, começar já):
   - reescrever gerador TRex (periódico + timestamp no payload);
   - medir baseline E o JITTER DA CADÊNCIA (valida a PREMISSA). ESTE número decide tudo.
```

---

## 8. TL;DR

```text
- C++ É viável: rebuild da imagem com bess local (fluxo oficial do developer-guide), não in-container.
- ANTES de codar: medir o jitter da cadência do RunTask (RR, 1c/1w). Decide viabilidade e anel.
- Inserção: executeFAR:farForwardUAction -> [SliceTAS] -> .rtr. Classe por 'qfi'. (CONFIRMADO)
- Módulo = 3 arquivos: slice_tas.cc/.h + módulo no module_msg.proto.
- Medição por fluxo NO RECEPTOR (IP interno + payload/HW timestamp). Measure interno só agrega.
- Egress limitado artificialmente (não 25 Gbps). Baseline: COM gating vs SEM.
- Visitar antes: queue.cc/.h, module_msg.proto, scheduler/traffic_class, Dockerfile/Makefile, up4.bess.
```
