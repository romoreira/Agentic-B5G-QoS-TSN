# SliceTAS no UPF: Time-Aware Shaper com Base de Tempo por Cadência de Egress

Plano de engenharia para dar **isolamento temporal (gating estilo TAS / 802.1Qbv) a múltiplos fluxos críticos com deadlines distintos** no egress N6 de um BESS-UPF (`upf-epc`), em contenção com tráfego concorrente/best-effort. Inspiração KeepON (cadência de egress como base de tempo, em vez de PTP). Documento de trabalho.

> **Status:** decisão de inserção fechada. **Mudança importante nesta versão:** a imagem do
> BESS é **só-binário** (sem source C++) → módulo C++ próprio NÃO é viável in-container.
> O caminho passa a ser **TAS montado com primitivas que o BESS já expõe** (Split/Queue +
> traffic-class scheduler via `add_tc`), configurado em Python no `up4.bess`, sem recompilar.

---

## Terminologia e baseline

Sem tiers comerciais. Classe por **requisito temporal**:
```text
- Fluxo CRÍTICO : período + deadline. VÁRIOS, com deadlines DIFERENTES. A GCL/gating protege cada um.
- CONCORRENTE / BEST-EFFORT : sem deadline. Usa capacidade residual.
```

Baseline do paper (registrado pelo autor como "BESS com TSN e sem"):
```text
- SEM gating temporal : pipeline atual (só policing por taxa via Qos). Egress imediato.
- COM gating temporal : pipeline + SliceTAS (gating por fluxo no egress).
Comparação: deadline-miss/PDV por fluxo crítico sob burst, um contra o outro.
```

---

## 0. Fatos confirmados pelos dumps da VM (não suposição)

```text
IMAGEM / BUILD  ← MUDANÇA NESTA VERSÃO
- Imagem: upf-bess:2.4.2-dev-mlx5 (build 285b658-dirty).
- find por qos.cc / module_msg.proto / pasta modules do BESS → VAZIO.
- find por bessd/bessctl → /usr/bin/bessd, /usr/bin/bessctl (BINÁRIOS).
- /opt/bess/bessctl existe (scripts de controle + up4.bess), mas NÃO há source C++.
- CONCLUSÃO: imagem SÓ-BINÁRIO. Compilar módulo C++ in-container é INVIÁVEL.
  → Plano A (módulo C++ próprio) só com rebuild da imagem por fora (pesado, ver §1B).
  → Plano PREFERIDO: TAS via primitivas existentes do BESS, em Python (§2). Sem recompilar.

PIPELINE / INSERÇÃO
- mode="dpdk", workers=1, hwcksum=false.
- Egress N6 (uplink) confirmado:
    executeFAR:farForwardUAction
      -> enp8s0np0Merge -> SrcEther(Update) -> enp8s0np0_measure(Measure)
      -> enp8s0np0QSplit(WorkerSplit) -> enp8s0np0Q0FastPO(QueueOut) -> PMDPort(N6)
- Ponto de inserção do gating: logo após executeFAR:farForwardUAction, antes de enp8s0np0Merge.

CLASSIFICAÇÃO
- 'qfi' escrito por appQERLookup::Qos, disponível como metadata no ponto de inserção. → chave do fluxo.
- IP interno do UE (10.250.0.x) sobrevive ao decap → identificador no RECEPTOR e cross-check.

SCHEDULING (limite duro do gate)
- show tc: worker 0 = round_robin entre 3 leaves; 1 worker, 1 core.
- Egress PMDPort drenado por poll loop round-robin, SEM timing fino.
- ports.py JÁ usa bess.add_tc(policy="rate_limit", resource="count", limit=...) no slow path.
  → o TC scheduler do BESS é a primitiva de gating reutilizável (sem C++).

MEDIÇÃO  ← AJUSTE IMPORTANTE
- O Measure interno do BESS AGREGA por pacote na pipeline; NÃO diferencia por fluxo.
  (autor já validou isso na prática). → NÃO serve como métrica por slice do paper.
- Métrica por fluxo TEM de ser no RECEPTOR (host TRex): ler IP interno (10.250.0.x)
  + timestamp colocado NO PAYLOAD pelo gerador. enp8s0np0 no host TRex tem PTP HW Clock (PHC 1).
- Measure interno fica como sanity-check AGREGADO apenas.

CAPACIDADE
- Portas 25 GbE. DECISÃO DO AUTOR: limitar artificialmente (NÃO usar 25 Gbps).
  → egress limitado a um teto baixo (ex.: centenas de Mbps) p/ o gargalo aparecer.
```

---

## 1. Caminhos de implementação

### 1A. PREFERIDO — TAS via primitivas do BESS (sem C++, sem rebuild)
```text
- Montar a sub-pipeline de gating no up4.bess (Python): Split/WildcardMatch por 'qfi'
  → Queue por fluxo → TC scheduler (add_tc) controlando a drenagem de cada fila.
- Ciclo de teste: editar .bess + recarregar (segundos). Reversível.
- Limitação: fica restrito às políticas de TC do binário (rate_limit / round_robin /
  weighted_fair / ...). NÃO é GCL 802.1Qbv arbitrária, mas é gating temporal por fila —
  suficiente p/ "isolamento temporal vs policing por taxa".

ÚNICO PENDENTE p/ confirmar quão longe vai sem C++:
  [ ] listar as políticas de TC que ESTE binário suporta:
        sudo docker exec bess bessctl run "help add_tc" 2>/dev/null || true
        sudo docker exec bess bessctl show tc
        # e checar a doc/strings do binário p/ políticas disponíveis:
        sudo docker exec bess sh -c 'bessd --help 2>&1 | head -40'
      → confirma se há policy capaz de janela temporal (ex.: rate_limit por 'cycle'/tempo)
        ou só por 'count'/'bit'. Define o teto do Plano 1A.
```

### 1B. FALLBACK — módulo C++ próprio (só se 1A não bastar)
```text
- Requer rebuild da imagem por fora (não in-container):
    - clonar o source do bess/upf-epc na versão 2.4.2 (-mlx5),
    - adicionar slice_tas.{cc,h} em core/modules/ + entrada no module_msg.proto,
    - rebuildar a imagem Docker (com suporte mlx5) e trocar no compose/run.
- Ciclo pesado (build do BESS+mlx5). Use só se o TC scheduler não der gating suficiente.
- Vantagem: GCL arbitrária, base de tempo por contagem de bytes (EPHC), dummy/anel sob controle.
```

> Recomendação: começar por 1A. Só migrar p/ 1B se a Etapa 3/4 mostrar que o gating por TC
> não honra os deadlines com jitter aceitável.

---

## 2. Arquitetura do gating (Plano 1A, em primitivas do BESS)

```text
        executeFAR:farForwardUAction
                  │
                  ▼
        ┌──────────────── sub-pipeline de gating (Python no up4.bess) ───────────────┐
        │  sliceSplit :: WildcardMatch/Split por 'qfi'                                │
        │     ├─ qfi=C1 → qC1 :: Queue ─┐                                             │
        │     ├─ qfi=C2 → qC2 :: Queue ─┤  cada Queue tem um TC (add_tc) que controla  │
        │     ├─ ...                    │  QUANDO drena (janela/rate por tempo)        │
        │     └─ best-effort → qBE :: Queue ─┘                                         │
        │                                                                            │
        │  TC scheduler (add_tc): reserva "vez de transmitir" p/ cada fila crítica    │
        │  na sua janela; BE só na capacidade residual.                               │
        └───────────────────────────────────┬─────────────────────────────────────────┘
                                             ▼
              enp8s0np0Merge → SrcEther → Measure → QSplit → QueueOut → PMDPort → N6
                                             │
                            (1º hop controlado descarta DUMMY por match, se houver anel)
```

Onde a inspiração KeepON entra (e por que o anel importa):
```text
- O egress é round-robin, 1c/1w, sem timing fino (CONFIRMADO em show tc).
- Manter o egress saturado (dummy quando a janela não tem dado real) regulariza a cadência
  do poll loop → estabiliza o "tempo" que o gating enxerga.
- No Plano 1A, o "anel" pode ser aproximado por uma Queue de dummies com TC próprio, OU
  deixado de fora se a Etapa 3 mostrar cadência estável o bastante. Decidir medindo.
- Base de tempo: no 1A vem do próprio TC scheduler (rate/tempo); no 1B viria do contador
  de bytes (EPHC). Etapa 3 decide se 1A é suficiente.
```

---

## 3. Inserção incremental (cada etapa funcional e reversível)

### Etapa T — Gerador periódico multi-fluxo + medição no receptor (PRÉ-REQUISITO)
```text
- Reescrever o gerador TRex: de STLTXCont(pps)+reload-1s → VÁRIOS fluxos PERIÓDICOS
  (pkt a cada Ti, com deadlines diferentes) + tráfego best-effort.
- Colocar timestamp de TX NO PAYLOAD (sobrevive ao decap GTP-U).
- MEDIR NO RECEPTOR (host TRex), por fluxo: identificar fluxo pelo IP interno (10.250.0.x),
  ler timestamp do payload, e/ou usar HW timestamp (enp8s0np0 tem PHC 1).
- NÃO usar PG ID (perde no decap). NÃO usar Measure interno como métrica por fluxo (agrega).
- LIMITAR egress artificialmente (teto baixo) p/ o gargalo importar (não 25 Gbps).
```

### Etapa 0 — Baseline "SEM gating" (pipeline atual)
```text
- Rodar Etapa T contra a pipeline atual (só policing por taxa).
- Medir jitter/PDV/deadline-miss POR FLUXO no receptor.
- Esperado: sob burst, fluxos críticos furam deadline mesmo com policing. (motivação)
```

### Etapa 1 — Split + Queues por fluxo, SEM gating temporal ainda
```text
- Inserir sliceSplit(qfi) + uma Queue por fluxo, todas drenando livremente (sem TC restritivo).
- Verificar: throughput == baseline, 0 drops, contadores por Queue == ofertado por fluxo.
- Valida a classificação por 'qfi' e a inserção, sem mudar timing.
```

### Etapa 2 — TC scheduler básico (gating por taxa/peso)
```text
- add_tc por fila: reservar capacidade p/ fluxos críticos, BE no residual.
- Ainda NÃO é janela temporal pura; é reserva por rate/peso. Medir deadline-miss.
- Já deve melhorar vs Etapa 0. Mostra "reserva > policing".
```

### Etapa 3 — Gating temporal + decisão sobre base de tempo / anel
```text
- Configurar o TC p/ aproximar janelas temporais (hiperperíodo = MMC dos períodos).
- Medir drift/jitter da cadência do egress sob carga, COM e SEM dummies.
- DECIDIR: TC scheduler basta? precisa anel (Queue de dummy)? ou estourou p/ Plano 1B (C++)?
- Define o MENOR DEADLINE honrável.
```

### Etapa 4 — Comparação-título: COM vs SEM gating
```text
- deadline-miss/PDV por fluxo crítico, sob burst: pipeline atual vs pipeline com gating.
- Com múltiplos deadlines distintos, mostrar que reserva-por-prioridade não honra todos
  e o gating temporal honra. ESTE é o resultado central.
```

### Etapa 5 — (opcional) GCL real → migra p/ Plano 1B se necessário
```text
- Se janelas arbitrárias 802.1Qbv forem necessárias e o TC não alcançar, aí sim módulo C++
  (1B) com GCL + EPHC + dummy/anel sob controle total. Decisão baseada na Etapa 3/4.
```

---

## 4. Deploy e ciclo de teste (Plano 1A — sem recompilar)

### 4.1 Snapshot (rollback garantido)
```bash
sudo docker exec bess cat /opt/bess/bessctl/conf/up4.bess  > up4.bess.orig
sudo docker exec bess cat /opt/bess/bessctl/conf/upf.jsonc > upf.jsonc.orig
sudo docker commit bess bess:pre-slicetas
```

### 4.2 Editar a pipeline (Python, em runtime)
```text
- Editar up4.bess: inserir sliceSplit + Queues + add_tc na seção de egress UL,
  trocando a linha:
    executeFAR:farForwardUAction -> ports[parser.core_ifname].rtr
  por uma sub-pipeline (Split por qfi → Queues → .rtr), com add_tc por Queue.
- Recarregar:
    sudo docker exec bess bessctl run file /opt/bess/bessctl/conf/up4.bess
```

### 4.3 Validação por etapa
```bash
sudo docker exec bess bessctl show pipeline | head -40
sudo docker exec bess bessctl show tc                 # confirmar TCs das Queues
sudo docker exec bess bessctl show module sliceSplit
sudo docker exec bess bessctl show port               # TX em enp8s0np0Fast
# medição REAL é no host TRex (receptor), por fluxo, via payload-timestamp / HW timestamp.
```

### 4.4 Rollback
```bash
sudo docker cp up4.bess.orig bess:/opt/bess/bessctl/conf/up4.bess
sudo docker exec bess bessctl run file /opt/bess/bessctl/conf/up4.bess
# ou rollback total:
sudo docker stop bess && sudo docker run ... bess:pre-slicetas
```

---

## 5. Critérios de sucesso por etapa

```text
T  gerador+medição → fluxos periódicos rodando; medição por fluxo no RECEPTOR funcionando.
0  baseline SEM    → deadline-miss/PDV por fluxo na pipeline atual; críticos furam sob burst.
1  split+queues    → throughput == baseline; 0 drops; contador por Queue == ofertado por fluxo.
2  TC por taxa     → deadline-miss < Etapa 0. Mostra reserva > policing.
3  gating temporal → jitter da cadência medido; menor deadline honrável; decisão anel/1B.
4  COM vs SEM      → gating honra todos os deadlines sob burst; reserva-prioridade não.  ← TÍTULO
5  GCL real (opc.) → só se necessário, via Plano 1B (C++/rebuild).
```

Métrica-título:
```text
deadline-miss / PDV por fluxo crítico, sob burst:  SEM gating  vs  COM gating temporal.
Múltiplos deadlines distintos → prioridade/policing não honra todos; gating sim.
Prova que timing ≠ taxa/prioridade no egress do UPF.
```

---

## 6. Riscos técnicos (confirmados pelos dumps)

```text
R0  Imagem só-binário: sem source C++ → módulo C++ exige rebuild por fora (1B). CONFIRMADO.
    Mitigação: Plano 1A (primitivas do BESS, sem recompilar).
R1  Poll loop round-robin, 1c/1w, egress PMDPort puxado → gating com jitter. CONFIRMADO (show tc).
    Mitigação: anel (Queue de dummy) e/ou TC bem ajustado; medir em Etapa 3.
R2  Measure interno agrega por pacote, NÃO por fluxo. CONFIRMADO pelo autor.
    Mitigação: medir no RECEPTOR por IP interno + timestamp no payload / HW timestamp.
R3  PG ID se perde no decap → nunca usar PG ID no RX; usar IP interno (10.250.0.x).
R4  Tráfego contínuo-por-taxa sem deadline → Etapa T: fluxos periódicos.
R5  25 GbE → AUTOR vai limitar egress artificialmente (teto baixo). p/ gargalo aparecer.
R6  TC scheduler pode não dar janela 802.1Qbv arbitrária → fallback Plano 1B (C++).
    Decidir na Etapa 3/4, não antes.
R7  Conjunto de fluxos pode ser infeasível (sem schedule) → reportar fronteira, não é bug.
R8  hwcksum=false (checksum em software) → ao ligar HW timestamp no RX, validar que não
    conflita com o caminho de checksum/medição.
```

---

## 7. Próximo passo imediato

```text
1. Confirmar o teto do Plano 1A — políticas de TC do binário:
     sudo docker exec bess bessctl show tc
     sudo docker exec bess sh -c 'bessd --help 2>&1 | head -40'
   (e qualquer doc de add_tc disponível). Me enviar a saída.
   → define se gating temporal por TC é suficiente ou se vamos p/ 1B.
2. Em paralelo (independe do BESS):
   - Etapa T: reescrever gerador TRex p/ fluxos periódicos + timestamp no payload.
   - Medição no receptor por IP interno (10.250.0.x) + HW timestamp (enp8s0np0, PHC 1).
   - Etapa 0: baseline de deadline-miss/PDV por fluxo, egress limitado artificialmente.
```

---

## 8. TL;DR

```text
- Imagem é SÓ-BINÁRIO → sem módulo C++ in-container. Plano A = TAS via primitivas do BESS
  (Split por qfi + Queue por fluxo + add_tc scheduler), em Python, sem recompilar. (CONFIRMADO)
- Fallback 1B (módulo C++) só com rebuild da imagem, se o TC não der gating suficiente.
- Inserção: executeFAR:farForwardUAction -> [gating] -> .rtr. Classe por 'qfi'. (CONFIRMADO)
- Medição POR FLUXO é no RECEPTOR (IP interno + timestamp no payload / HW timestamp).
  Measure interno agrega, não serve por slice. (CONFIRMADO pelo autor)
- Egress limitado artificialmente (não 25 Gbps). (DECISÃO DO AUTOR)
- Limite do gate: round-robin 1c/1w → anel pode ser preciso p/ estabilizar a cadência.
- Baseline: COM gating temporal vs SEM (pipeline atual, só policing).
- Pendente único: listar políticas de TC do binário p/ fixar o teto do Plano 1A.
```
