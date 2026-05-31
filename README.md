# SliceTAS no UPF: Time-Aware Shaper com Base de Tempo por Cadência de Egress

Plano de engenharia para inserir um **Time-Aware Shaper (TAS, estilo 802.1Qbv) no egress do BESS-UPF (`upf-epc`)**, dando isolamento temporal a **múltiplos fluxos críticos com deadlines distintos** que disputam o egress N6 com tráfego concorrente/best-effort. Base de tempo derivada da cadência de transmissão (inspiração KeepON / EPHC), não de PTP. Documento de trabalho.

> **Status:** decisão de inserção FECHADA. Pipeline, build, classificação, scheduling e medição confirmados a partir dos dumps reais da VM. Resta apenas localizar o source-tree do BESS dentro do container (ver §1).

---

## Terminologia

Sem tiers comerciais (Gold/Silver/Bronze). Classe por **requisito temporal**:

```text
- Fluxo CRÍTICO : tem período e deadline. VÁRIOS, com deadlines DIFERENTES.
                  A GCL protege cada um com janelas reservadas.
- CONCORRENTE / BEST-EFFORT : sem deadline. Usa capacidade residual.
O TAS precisa honrar o conjunto {C1..Cn} simultaneamente — problema clássico de GCL.
```

---

## 0. Fatos confirmados pelos dumps (não suposição)

```text
BUILD
- Imagem: upf-bess:2.4.2-dev-mlx5 (build 285b658-dirty → árvore já modificável).
- Toolchain DENTRO do container: g++ e make presentes. → CENÁRIO A (compilar in-container).
- PENDENTE: /opt/bess/core/modules/ NÃO existe nesse path. O source do BESS está em outro
  lugar na imagem. É a ÚNICA peça de localização que falta (ver §1).

PIPELINE / INSERÇÃO
- mode = "dpdk", workers = 1, hwcksum = false.
- Egress N6 (uplink) confirmado:
    executeFAR:farForwardUAction
      -> enp8s0np0Merge -> enp8s0np0SrcEther(Update) -> enp8s0np0_measure(Measure)
      -> enp8s0np0QSplit(WorkerSplit) -> enp8s0np0Q0FastPO(QueueOut) -> PMDPort(N6)
- Ponto de inserção do SliceTAS: imediatamente após executeFAR:farForwardUAction,
  ANTES de enp8s0np0Merge.

CLASSIFICAÇÃO
- 'qfi' é escrito por appQERLookup::Qos (values=[{'attr_name':'qfi'}]) e está disponível
  como metadata no ponto de inserção. → campo natural p/ identificar cada fluxo crítico.
- IP interno do UE (10.250.0.x) sobrevive ao decap → identificador alternativo/cross-check.

SCHEDULING (limite duro do gate)
- show tc: worker 0 roda policy=round_robin entre 3 leaves
  (enp7s0np0Q0FastPI, enp8s0np0Q0FastPI, pfcpPI). 1 worker, 1 core.
- Egress é PMDPort DRENADO pelo poll loop em round-robin — SEM noção de tempo.
  → A granularidade/jitter do gate é limitada por esse poll loop. (ver R1 e §2)
- ports.py JÁ usa bess.add_tc(policy="rate_limit", resource="count", ...) p/ o slow path.
  → o scheduler do BESS sabe rate-limitar tasks; primitiva reutilizável p/ o gate.

MEDIÇÃO (resolvida)
- measure_upf=true → Timestamp+Measure JÁ presentes nas duas portas
  (enp7s0np0_timestamp/_measure e enp8s0np0_timestamp/_measure). Latência já instrumentada.
- RX no host TRex (enp8s0np0): ethtool -T mostra hardware-receive + PTP Hardware Clock 1.
  → jitter mensurável por HW timestamp de verdade.
- Problema do PG ID que se perde no decap: contornado por Measure (payload) + IP interno.

CAPACIDADE
- Portas a 25,000 Mbps (25 GbE), NÃO 1 Gbps. A contenção precisa empurrar perto de 25 Gbps
  OU o egress deve ser limitado artificialmente no experimento p/ o gargalo importar.
```

---

## 1. Único item pendente para a decisão 100% pura

```text
[ ] Localizar o source-tree do BESS dentro do container (para Cenário A de build):
      sudo docker exec bess sh -c 'find / -name "qos.cc" 2>/dev/null'
      sudo docker exec bess sh -c 'find / -name "*.bnf" 2>/dev/null | head'
      sudo docker exec bess sh -c 'find / -name "build.py" -path "*bess*" 2>/dev/null'
      sudo docker exec bess sh -c 'ls -d /bess* /opt/* 2>/dev/null'
    → revela onde ficam modules/, o build.py e os protobufs (.proto/.bnf) do módulo.
      Com isso, o esqueleto do SliceTAS (.cc/.h/.proto) é gerado nos caminhos certos.
```

Tudo o mais para decidir já está nos dumps.

---

## 2. Arquitetura do módulo (ajustada à realidade do scheduler)

```text
        executeFAR:farForwardUAction
                  │
                  ▼
        ┌─────────────────────── SliceTAS (módulo BESS novo) ───────────────────────┐
        │ ProcessBatch():                                                            │
        │   lê metadata 'qfi' (e/ou IP interno) → fila[fluxo]                         │
        │   filas críticas ordenadas por deadline (EDF); best-effort em FIFO          │
        │                                                                            │
        │ RunTask()  (anexado ao worker via attach_task; agendado pelo TC do BESS):  │
        │   now  = base_de_tempo()           # contador de bytes/pkt TX (EPHC-like)   │
        │   flow = GCL.fluxo_da_janela(now)  # janela atual do hiperperíodo           │
        │   se fila[flow] tem pkt elegível:  emite pkt crítico                        │
        │   senão, janela livre:             emite best-effort se houver              │
        │   senão (manter cadência):         emite DUMMY marcado  ← "anel"            │
        └───────────────────────────────────┬─────────────────────────────────────────┘
                                             ▼
              enp8s0np0Merge → SrcEther → Measure → QSplit → QueueOut → PMDPort → N6
                                             │
                            (1º hop controlado: regra de match descarta DUMMY)
```

Por que o "anel" importa AQUI (confirmado pelo `show tc`):
```text
- O egress é PMDPort drenado por poll loop round-robin, 1 worker/1 core, sem timing fino.
- Se o RunTask só roda "quando sobra vez no round-robin", o gate abre/fecha com jitter.
- Manter o egress saturado (dummy quando não há dado) faz o RunTask rodar de forma
  contínua e regular → a base de tempo por bytes fica estável apesar do round-robin.
- Alternativa a investigar (Etapa 3): ancorar o gate no add_tc(rate_limit) que o BESS
  já usa, em vez de (ou junto com) o contador de bytes.
```

Mapeamento KeepON → SliceTAS:
```text
CP-PMD satura link            → RunTask emite dummy p/ manter cadência (combate o RR jitter)
EPHC (relógio por contagem)   → contador de bytes/pkt TX no RunTask
Scheduled insertion (slot)    → GCL abre janela do fluxo crítico Ci
Ring partitioning             → filas por fluxo crítico + best-effort
Dummy morre no 1º switch CRC  → dummy marcado morre no 1º hop por match (sem corromper CRC)
```

---

## 3. Inserção incremental, módulo a módulo (cada etapa funcional e reversível)

### Etapa 0 — Baseline mensurável (sem código de scheduling)
```text
- Já há Timestamp+Measure nas portas. Ler latência/jitter por fluxo na pipeline ATUAL.
- Tráfego: vários fluxos periódicos + concorrente em contenção (Etapa T).
- Esperado: sob burst, fluxos críticos sofrem jitter/atraso mesmo com policing. (motivação)
```

### Etapa 1 — Passthrough (esqueleto, sem lógica)
```text
- SliceTAS repassa o batch (ProcessBatch → EmitPacket). Sem fila, sem task.
- Inserir antes de enp8s0np0Merge. Verificar: carrega, throughput igual, 0 drops.
- Falha aqui = build/inserção, não lógica. Isola o risco.
```

### Etapa 2 — Classificação + filas (sem gate)
```text
- Classifica por 'qfi' (e cross-check por IP interno). Contadores por fluxo.
- Emite imediato (FIFO/prioridade por fila). Verificar contadores == ofertado por fluxo.
```

### Etapa 3 — Base de tempo (decisão de design)
```text
- Adicionar contador de bytes/pkt → "now". Expor como métrica.
- Medir drift("now" vs system clock) sob carga, COM e SEM saturação.
- DECIDIR: contador de bytes basta, ou ancorar no add_tc(rate_limit) do BESS, ou precisa anel.
- Define o MENOR DEADLINE honrável (deadlines < jitter da base não são confiáveis).
```

### Etapa 4 — Gate temporal multi-fluxo (o TAS)
```text
- GCL: hiperperíodo = MMC dos períodos; uma janela por fluxo crítico; EDF dentro da fila.
- RunTask consulta gate por "now" e emite o fluxo da janela.
- Medir deadline-miss/PDV POR FLUXO. Comparar com Etapa 0 e com FIFO/prioridade.
- EXPERIMENTO-TÍTULO: prioridade vs gate temporal, com múltiplos deadlines.
```

### Etapa 5 — Anel/saturação (provável necessário, dado o RR)
```text
- Emite dummy marcado quando nenhuma fila tem pkt elegível na janela.
- Drop do dummy no 1º hop por match. Medir overhead de banda vs ganho de estabilidade.
- Se Etapa 3 mostrou base estável sem dummy, é opcional — registrar honestamente.
```

### Etapa 6 — GCL reconfigurável online
```text
- GCL como comando de módulo (bessctl) ou arg atualizável; admite/remove fluxos em runtime.
- Opcional: amarrar à modificação PFCP (pfcpsim/pfcpctl).
```

### Etapa T — Tráfego periódico multi-fluxo (pré-requisito das Etapas 0+)
```text
- Migrar de STLTXCont(pps)+reload-1s para VÁRIOS fluxos PERIÓDICOS (pkt a cada Ti) + best-effort.
- Timestamp de TX NO PAYLOAD (sobrevive ao decap). Fluxo por IP interno (10.250.0.x).
- Medir no RX por payload-timestamp (Measure) ou HW timestamp (enp8s0np0 tem PHC). NÃO PG ID.
- ATENÇÃO 25 GbE: dimensionar contenção perto de 25 Gbps ou limitar o egress no teste.
```

---

## 4. Deploy e ciclo de teste (Cenário A — compilar in-container)

### 4.1 Snapshot (rollback garantido)
```bash
sudo docker exec bess cat /opt/bess/bessctl/conf/up4.bess  > up4.bess.orig
sudo docker exec bess cat /opt/bess/bessctl/conf/upf.jsonc > upf.jsonc.orig
sudo docker commit bess bess:pre-slicetas
```

### 4.2 Localizar source e compilar (depois de §1)
```bash
# achar onde está o source do BESS (modules/, build.py, .proto)
sudo docker exec bess sh -c 'find / -name "qos.cc" 2>/dev/null'
# copiar o módulo novo para .../core/modules/ (+ .proto correspondente)
# recompilar dentro do container:
sudo docker exec bess sh -c 'cd <BESS_SRC> && ./build.py'   # caminho sai do find
# reiniciar e recarregar:
sudo docker restart bess
sudo docker exec bess bessctl run file /opt/bess/bessctl/conf/up4.bess
```

### 4.3 Inserir na pipeline (diff mínimo no up4.bess)
```python
# ANTES:
# executeFAR:farForwardUAction -> ports[parser.core_ifname].rtr
# (lembrando: .rtr encadeia Merge->SrcEther->Measure->QSplit->QueueOut->PMDPort)

# DEPOIS (Etapa 1, passthrough):
executeFAR:farForwardUAction \
    -> sliceTAS::SliceTAS() \
    -> ports[parser.core_ifname].rtr
```

### 4.4 Validação por etapa
```bash
sudo docker exec bess bessctl show pipeline | head -30
sudo docker exec bess bessctl show module sliceTAS
sudo docker exec bess bessctl show module sliceTAS | grep -i drop
sudo docker exec bess bessctl show port          # TX em enp8s0np0Fast
sudo docker exec bess bessctl show tc            # confirmar task do SliceTAS anexada
```

### 4.5 Rollback
```bash
sudo docker cp up4.bess.orig bess:/opt/bess/bessctl/conf/up4.bess
sudo docker exec bess bessctl run file /opt/bess/bessctl/conf/up4.bess
# ou rollback total:
sudo docker stop bess && sudo docker run ... bess:pre-slicetas
```

---

## 5. Critérios de sucesso por etapa

```text
0  baseline     → jitter/PDV/deadline-miss por fluxo na pipeline atual; críticos sofrem sob burst.
1  passthrough  → throughput == baseline; drops == 0.
2  classific.   → contadores por fluxo == ofertado por fluxo (via qfi).
3  base tempo   → drift("now") medido; menor deadline honrável definido; decisão sobre anel.
4  gate (TAS)   → deadline-miss de TODOS os críticos sob burst < Etapa 0 e < prioridade.  ← TÍTULO
5  anel (opc.)  → base mais estável; custo de banda em dummy quantificado.
6  GCL online   → schedule muda em runtime sem reload; latência de reconfiguração.
```

Métrica-título:
```text
deadline-miss / PDV por fluxo crítico, sob burst:  prioridade  vs  SliceTAS (gate temporal)
Com múltiplos deadlines distintos, prioridade não honra todos; o gate (GCL) sim.
Prova que timing ≠ taxa/prioridade no egress do UPF.
```

---

## 6. Riscos técnicos (específicos, confirmados pelos dumps)

```text
R1  Poll loop round-robin, 1 worker/1 core, egress PMDPort puxado → gate com jitter.
    CONFIRMADO em show tc. Mitigar com anel (Etapa 5) e/ou add_tc(rate_limit). Medir em Etapa 3.
R2  Source do BESS não está em /opt/bess/core/modules. Localizar antes de codar (§1).
    Build in-container é viável (g++/make presentes) — Cenário A.
R3  Dummy no N6 polui rede sem drop no 1º hop → 1º hop controlado dropa por match; sem CRC.
R4  PG ID se perde no decap → medir por Measure (payload) + IP interno; nunca PG ID no RX.
R5  Tráfego contínuo-por-taxa não tem deadline → Etapa T: fluxos periódicos.
R6  25 GbE: gargalo só importa perto de 25 Gbps → dimensionar contenção ou limitar egress.
R7  Conjunto de fluxos pode ser infeasível (GCL sem solução) → reportar fronteira, não é bug.
R8  hwcksum=false: checksums em software. Se ligar timestamp/medição HW no RX, validar que
    não conflita com o caminho de checksum atual.
```

---

## 7. Próximo passo imediato

```text
1. Rodar os finds de §1 → localizar source do BESS. Me enviar a saída.
   → gero o esqueleto do SliceTAS (.cc/.h/.proto) nos caminhos certos + diff do up4.bess.
2. Em paralelo (independe do módulo):
   - Etapa T: reescrever o gerador TRex p/ vários fluxos periódicos + timestamp no payload.
   - Etapa 0: ler Measure/HW-timestamp e produzir o baseline de jitter por fluxo.
```

---

## 8. TL;DR

```text
- Classes por requisito temporal; múltiplos fluxos críticos com deadlines diferentes.
- Inserção: executeFAR:farForwardUAction -> [SliceTAS] -> .rtr   (CONFIRMADO)
- Classificação por 'qfi' (escrito por appQERLookup) + IP interno.  (CONFIRMADO)
- Build: Cenário A, compilar in-container (g++/make presentes).     (CONFIRMADO)
- Limite do gate: poll loop round-robin 1c/1w → anel estabiliza a base de tempo. (CONFIRMADO)
- Medição: Timestamp+Measure já na pipeline + HW timestamp no RX (PHC 1). (CONFIRMADO)
- 25 GbE: ajustar contenção/limite de egress.                       (CONFIRMADO)
- Pendente único: localizar source-tree do BESS no container (§1).
```
