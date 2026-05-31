# SliceTAS no UPF: Time-Aware Shaper com Base de Tempo por Cadência de Egress

Plano de engenharia para inserir um **Time-Aware Shaper (TAS, estilo 802.1Qbv) no egress do BESS-UPF (`upf-epc`)**, capaz de dar isolamento temporal a **múltiplos fluxos críticos com deadlines distintos** que disputam o egress N6 com tráfego concorrente/best-effort. A base de tempo é derivada da cadência de transmissão (inspiração KeepON / EPHC), não de PTP. Documento de trabalho, não de paper.

---

## Terminologia (importante)

Este trabalho **não** usa tiers comerciais de slice (Gold/Silver/Bronze). Isso era a moldura do trabalho antigo de QoS por taxa e é a errada para um paper de determinismo de timing.

```text
Classe de tráfego, por REQUISITO TEMPORAL:
  - Fluxo CRÍTICO   : tem período e deadline. Pode haver VÁRIOS, com deadlines DIFERENTES.
                      É o que a GCL protege com janelas reservadas.
  - Tráfego CONCORRENTE / BEST-EFFORT : sem deadline. Usa a capacidade residual.

Não há "um fluxo a proteger". Há um CONJUNTO de fluxos críticos {C1, C2, ..., Cn},
cada um com seu período/deadline, e o TAS precisa satisfazer todos simultaneamente.
Esse é exatamente o problema que uma Gate Control List foi feita para resolver.
```

---

## 0. Resumo da decisão técnica (confirmado pela pipeline)

A pipeline `up4.bess` foi lida. Fatos confirmados (não suposição):

```text
- Stack: upf-epc (OMEC). Caminho de uplink termina em:
    executeFAR:farForwardUAction -> ports[core_ifname].rtr     ← egress N6, salto único
- Enforcement atual = policing por TAXA (módulos Qos token-bucket appQERLookup/sessionQERLookup),
  que classificam green/yellow/red e DROPAM o red (-> Sink()). NÃO há gate temporal.
  → "taxa ≠ timing" está literalmente provado na pipeline: não existe escalonamento por tempo.
- Já existe o módulo Timestamp na árvore (pfcpPI_timestamp::Timestamp()).
  → medição de jitter por payload-timestamp é viável SEM depender do PG ID do TRex.
- Egress UL vai DIRETO de executeFAR para a porta. Não há fila/buffer temporal no caminho.
```

Decisão central:

```text
- Ponto de inserção do TAS: entre  executeFAR:farForwardUAction  e  ports[core_ifname].rtr.
  Inserção cirúrgica, um único ponto. Nada upstream (decap/PDR/FAR/QER) é tocado.
- Esforço: módulo BESS novo em C++ (~centenas de linhas), userspace, SEM driver.
- Base de tempo: contador de bytes/pacotes no RunTask do módulo (estilo EPHC), não PTP.
- Anel/saturação: manter egress sempre transmitindo (dummy quando nenhum fluxo crítico tem
  pacote pronto na janela) estabiliza a base de tempo contra o jitter do task scheduler do
  BESS. Este é o ponto fraco real do TAS em software, e é o que o "anel" do KeepON resolve.
- Dummy: pacote MARCADO (EtherType reservado / IP buraco-negro), descartado no 1º hop
  controlado por regra de match. NÃO corromper CRC (evita risco de FCS em HW na Mellanox).
```

---

## 1. Arquivos que você deve inspecionar e me enviar (para fechar a decisão de código)

Já vi: `up4.bess`, `upf_bringup.sh`, `traffic_model.py`, `run_trex_dynamic_4slice.py`.
Para uma decisão de inserção **pura** (sem suposição), faltam estes. Em ordem de prioridade:

### Prioridade 1 — definem SE e COMO o módulo é construído
```text
[ ] conf/upf.jsonc
      → mode (dpdk/sim/cndp), workers, hwcksum, tabelas, enable_slice_metering.
        Decide quantos workers/cores e se a Mellanox está mesmo em DPDK no caminho.

[ ] A árvore de módulos do BESS (como o build aceita módulos novos):
      sudo docker exec bess ls -la /opt/bess/core/modules/ | head -60
      sudo docker exec bess ls -la /opt/bess/core/modules/qos.*       # referência: Qos
      sudo docker exec bess ls -la /opt/bess/core/modules/queue.*     # referência: Queue
      sudo docker exec bess ls -la /opt/bess/core/modules/timestamp.* # referência: Timestamp/Measure
      → confirma a API de módulo (ProcessBatch/RunTask) da SUA versão do BESS e dá
        2 templates prontos (Qos = classificação por campos; Queue = task de egress).

[ ] Como o container do BESS foi buildado (Dockerfile / imagem):
      sudo docker inspect bess --format '{{.Config.Image}}'
      sudo docker exec bess bessctl show version
      → decide se dá para recompilar um módulo dentro do container ou se precisa
        rebuildar a imagem (muda totalmente o ciclo de deploy/teste).
```

### Prioridade 2 — definem a CLASSIFICAÇÃO de fluxo e a base de tempo
```text
[ ] conf/parser.py  (referenciado por up4.bess: Parser, table_size_*, atributos)
      → confirma quais metadados existem no pacote no ponto de inserção: qfi, fseid,
        qer_id, src_iface. Decide o campo que identifica cada fluxo crítico no TAS
        (qfi já é escrito por appQERLookup; é o candidato natural para classe TSN).

[ ] conf/ports.py  (port.Port, setup_port, .rtr, .bpf)
      → mostra o que ".rtr" realmente é (provável Merge/checksum + PMDPort) e como o
        egress é dirigido. Confirma se há task scheduler explícito ou PMDPort puxando.

[ ] bessctl show pipeline   (estado RUNTIME, não só o arquivo)
      sudo docker exec bess bessctl show pipeline
      sudo docker exec bess bessctl show tc        # task classes / workers / scheduling
      sudo docker exec bess bessctl show worker
      → REVELA a granularidade temporal real do scheduler (o limite duro do seu gate,
        e portanto o menor deadline crítico que você consegue honrar).
```

### Prioridade 3 — definem a MEDIÇÃO de timing
```text
[ ] Como você captura/contabiliza hoje no N6 (você disse: "só conta pacotes").
      sudo docker exec bess bessctl show module <porta core>   # contadores
      → confirma se há Measure disponível ou se precisa adicionar Timestamp+Measure.

[ ] Capacidade de timestamp HW da Mellanox no RX (lado receptor):
      ethtool -T <iface_rx>
      → decide se o jitter é medido por HW timestamp (preferível) ou por
        Timestamp/Measure do BESS no payload (sobrevive ao decap).
```

> Com Prioridade 1 + 2 eu te dou a assinatura exata do módulo (gates in/out, atributos
> de metadata lidos, estrutura da GCL e do contador-relógio) e o diff no `up4.bess`.
> Prioridade 3 fecha o lado da medição.

---

## 2. Arquitetura do módulo (esqueleto conceitual)

```text
        executeFAR:farForwardUAction
                  │
                  ▼
        ┌───────────────────────────── SliceTAS (módulo BESS novo) ─────────────────────┐
        │  ProcessBatch():                                                               │
        │    classifica pkt por FLUXO (qfi / fseid / IP interno) → fila[fluxo]           │
        │    fluxos críticos: fila ordenada por deadline (EDF); best-effort: FIFO        │
        │                                                                                │
        │  RunTask()  (chamado pelo scheduler do BESS):                                  │
        │    now  = base_de_tempo()             # contador de bytes/pkt egressados (EPHC) │
        │    flow = GCL.fluxo_da_janela(now)    # qual fluxo crítico tem a janela atual   │
        │    se fila[flow] tem pkt no prazo:  emite pkt real do fluxo crítico            │
        │    senão, janela best-effort/livre: emite pkt de best-effort se houver         │
        │    senão (manter cadência):         emite DUMMY marcado  ← "anel"              │
        └───────────────────────────────────┬────────────────────────────────────────────┘
                                             ▼
                                   ports[core_ifname].rtr  → N6
                                             │
                                   (1º hop controlado: regra de match descarta DUMMY)
```

Componentes mínimos:

```text
1. Classificador     — casa o fluxo por um campo JÁ presente (qfi escrito por appQERLookup),
                       distinguindo cada fluxo crítico Ci e o tráfego best-effort.
2. Filas             — uma por fluxo crítico + uma(s) best-effort. Críticas ordenadas por
                       deadline (EDF dentro da fila).
3. GCL               — tabela cíclica {janela → fluxo crítico permitido}, com hiperperíodo
                       = MMC dos períodos dos fluxos críticos. Reconfigurável via arg.
4. Base de tempo     — contador de bytes/pacotes egressados → "now" sem PTP (EPHC-like).
5. Saturação (anel)  — emite dummy marcado quando nenhuma fila tem pacote elegível na janela,
                       para o RunTask rodar contínuo e a base de tempo ficar estável.
6. Dummy drop        — 1º hop (módulo BESS de saída OU receptor) dropa por match.
```

Mapeamento KeepON → SliceTAS:

```text
CP-PMD (satura link)          → RunTask emite dummy p/ manter cadência
EPHC (relógio por contagem)   → contador de bytes/pkt no RunTask
Scheduled insertion (slot)    → GCL abre janela do fluxo crítico Ci no instante certo
Ring partitioning             → filas por fluxo crítico + best-effort
Dummy morre no 1º switch CRC  → dummy marcado morre no 1º hop por match (sem CRC)
```

---

## 3. Estratégia de inserção: incremental, módulo a módulo

A regra de ouro: **cada etapa deixa a pipeline funcional e mensurável.** Nunca inserir o TAS completo de uma vez. Ordem proposta, do menos ao mais arriscado.

### Etapa 0 — Baseline mensurável (NENHUM código de scheduling)
Objetivo: provar que o setup atual NÃO tem isolamento temporal, e ter números de referência.
```text
- Inserir SÓ medição: Timestamp no ingress + Measure no egress (ou HW timestamp no RX).
- Rodar tráfego periódico (ver Etapa T) com VÁRIOS fluxos críticos + concorrente em contenção.
- Medir jitter/PDV e deadline-miss POR FLUXO crítico com a pipeline ATUAL (passthrough).
- Resultado esperado: sob burst, os fluxos críticos sofrem jitter/atraso mesmo com policing. (motivação)
```

### Etapa 1 — Módulo passthrough (esqueleto, sem lógica)
Objetivo: validar build, deploy e inserção sem mudar comportamento.
```text
- Criar SliceTAS que só repassa o batch (ProcessBatch → EmitPacket, sem fila, sem task).
- Inserir entre executeFAR:farForwardUAction e .rtr.
- Verificar: pipeline carrega, throughput inalterado, zero drops.
- Se algo quebrar aqui, é build/inserção — não lógica. Isola o risco.
```

### Etapa 2 — Classificação + filas (sem gate ainda)
Objetivo: provar que cada fluxo é identificável no ponto de inserção.
```text
- SliceTAS classifica por fluxo e conta por fila (contadores por fluxo crítico + best-effort).
- Ainda emite tudo imediatamente (FIFO por fila, sem janela temporal).
- Verificar: contadores por fluxo batem com o tráfego ofertado. Sem gate ainda.
```

### Etapa 3 — Base de tempo (contador-relógio), ainda sem gate
Objetivo: validar o "now" derivado de bytes antes de usá-lo para decidir.
```text
- Adicionar o contador de bytes/pkt e expor "now" como métrica.
- Comparar "now" contra o relógio do sistema sob carga: medir o drift/jitter da base.
- Isso define o MENOR DEADLINE crítico honrável: se a base tem jitter J, deadlines < ~J
  não são confiáveis. Decide também se o anel (Etapa 5) é necessário.
```

### Etapa 4 — Gate temporal multi-fluxo (o TAS de verdade)
Objetivo: introduzir a GCL e o isolamento por janela para vários fluxos críticos.
```text
- GCL com hiperperíodo = MMC dos períodos dos fluxos críticos; cada Ci tem sua janela.
- RunTask consulta o fluxo da janela por "now" e emite só o fluxo permitido (EDF na fila).
- Medir jitter/PDV/deadline-miss POR FLUXO de novo. Comparar contra Etapa 0.
- EXPERIMENTO-CHAVE: prioridade estrita (Etapa 2 FIFO/prioridade) vs gate temporal (Etapa 4).
  Se o gate honra os deadlines de TODOS os fluxos críticos sob burst e a prioridade não,
  a tese está provada.
```

### Etapa 5 — Saturação/anel (só se Etapa 3 mostrar base instável)
Objetivo: estabilizar a base de tempo emitindo dummy marcado.
```text
- Emitir dummy marcado quando nenhuma fila tem pacote elegível na janela atual.
- Adicionar drop do dummy no 1º hop (regra de match).
- Medir overhead (banda gasta em dummy) e ganho de estabilidade da base.
- Se a base já era estável sem dummy, ESTA ETAPA É OPCIONAL — registre isso honestamente.
```

### Etapa 6 — GCL reconfigurável online
Objetivo: mudar o schedule sem recarregar a pipeline.
```text
- Expor a GCL como comando de módulo (bessctl) ou via arg atualizável.
- Permite admitir/remover fluxos críticos ou mudar janelas em runtime.
- Opcional: amarrar à modificação PFCP (pfcpsim/pfcpctl).
```

### Etapa T — Tráfego periódico multi-fluxo (pré-requisito das Etapas 0+)
Necessária independente do módulo. O gerador atual é contínuo-por-taxa, sem deadline.
```text
- Migrar de STLTXCont(pps) com reload de 1s para VÁRIOS fluxos PERIÓDICOS, cada um com
  seu período/deadline (pkt a cada Ti), mais tráfego concorrente/best-effort.
- Embutir timestamp de TX NO PAYLOAD (sobrevive ao decap GTP-U).
- Fluxo identificado pelo IP interno (10.250.0.x) e/ou porta, que sobrevivem ao decap.
- Medir no RX por payload-timestamp ou HW timestamp — NÃO por PG ID (que se perde).
```

---

## 4. Deploy e ciclo de teste (lento, reversível)

Princípio: **toda mudança é reversível em 1 comando** (recarregar `up4.bess` original).

### 4.1 Snapshot antes de qualquer coisa
```bash
sudo docker exec bess cat /opt/bess/bessctl/conf/up4.bess > up4.bess.orig
sudo docker exec bess cat /opt/bess/bessctl/conf/upf.jsonc > upf.jsonc.orig
sudo docker commit bess bess:pre-slicetas    # rollback total da imagem
```

### 4.2 Ciclo de deploy de um módulo novo (depende da Prioridade 1)
```text
A) Build dentro do container (se /opt/bess tem toolchain):
   - copiar slice_tas.cc/.h para /opt/bess/core/modules/
   - recompilar (dentro do container): ./build.py  ou  make -C core
   - reiniciar bess + recarregar up4.bess

B) Rebuild da imagem (se o container é "magro", sem toolchain):
   - adicionar o módulo ao código-fonte do upf-epc/bess
   - rebuildar a imagem Docker do bess e trocá-la no compose/run
```
> Qual cenário vale só sai depois de ver `docker inspect` + `ls /opt/bess/core`.

### 4.3 Inserir o módulo na pipeline (diff mínimo no up4.bess)
```python
# ANTES (linha real da sua pipeline):
# executeFAR:farForwardUAction -> ports[parser.core_ifname].rtr

# DEPOIS (Etapa 1, passthrough):
executeFAR:farForwardUAction \
    -> sliceTAS::SliceTAS() \
    -> ports[parser.core_ifname].rtr
```

### 4.4 Validação a cada etapa
```bash
sudo docker exec bess bessctl show pipeline | head -20
sudo docker exec bess bessctl show module sliceTAS
sudo docker exec bess bessctl show module sliceTAS | grep -i drop
sudo docker exec bess bessctl show port
```

### 4.5 Rollback (sempre disponível)
```bash
sudo docker cp up4.bess.orig bess:/opt/bess/bessctl/conf/up4.bess
sudo docker exec bess bessctl run file /opt/bess/bessctl/conf/up4.bess
# OU rollback total da imagem:
sudo docker stop bess && sudo docker run ... bess:pre-slicetas
```

---

## 5. Critérios de sucesso por etapa (o que medir)

```text
Etapa 0  baseline      → jitter/PDV/deadline-miss POR FLUXO com pipeline atual;
                         fluxos críticos sofrem sob burst.
Etapa 1  passthrough   → throughput == baseline, drops == 0. (valida build/inserção)
Etapa 2  classific.    → contadores por fluxo == tráfego ofertado por fluxo.
Etapa 3  base de tempo → drift("now" vs system clock) medido; define menor deadline honrável;
                         decide necessidade de anel.
Etapa 4  gate (TAS)    → deadline-miss de TODOS os fluxos críticos sob burst MENOR que
                         Etapa 0 e que FIFO/prioridade. ESTE é o número-título.
Etapa 5  anel (opc.)   → base de tempo mais estável; custo em banda de dummy quantificado.
Etapa 6  GCL online    → schedule muda em runtime sem reload; latência de reconfiguração.
```

Métrica-título do trabalho:
```text
deadline-miss / PDV por fluxo crítico, sob burst:  prioridade  vs  SliceTAS (gate temporal)
Com MÚLTIPLOS fluxos críticos de deadlines diferentes, prioridade não consegue honrar todos
simultaneamente; o gate temporal (GCL) sim. Isso prova que timing ≠ taxa/prioridade no UPF.
```

---

## 6. Riscos técnicos (específicos deste setup)

```text
R1  Granularidade do task scheduler do BESS limita o menor deadline honrável.
    → medir em `bessctl show tc/worker`; usar anel (saturação) se o jitter do task for alto.
R2  Recompilar módulo pode exigir rebuild da imagem (container magro).
    → checar Dockerfile ANTES; ter bess:pre-slicetas para rollback.
R3  Dummy no N6 polui a rede se não houver drop no 1º hop.
    → você já resolveu: 1º hop controlado dropa por match. NÃO corromper CRC.
R4  Medição por PG ID do TRex se perde no decap (problema conhecido).
    → timestamp no PAYLOAD + fluxo por IP interno. Não usar PG ID p/ RX.
R5  Tráfego contínuo-por-taxa não tem deadline.
    → Etapa T: vários fluxos periódicos antes de qualquer medição de determinismo.
R6  Mellanox em DPDK → driver de kernel fora do caminho.
    → por isso o mecanismo é módulo BESS, não driver. (confirmar mode em upf.jsonc)
R7  Conjunto de fluxos críticos pode ser infeasível (GCL sem solução).
    → o hiperperíodo e a soma das janelas precisam caber no ciclo; se não couber, é
      resultado válido (limite do egress), não bug. Reportar a fronteira de feasibilidade.
```

---

## 7. Próximo passo imediato

```text
1. Enviar arquivos da Prioridade 1 (upf.jsonc, ls de core/modules, docker inspect/version).
   → defino a assinatura exata do SliceTAS e o cenário de build (A ou B).
2. Enviar Prioridade 2 (parser.py, ports.py, show pipeline/tc/worker).
   → defino o campo de classificação de fluxo e a granularidade real do gate.
3. Rodar Etapa 0 (baseline) + Etapa T (vários fluxos periódicos) em paralelo ao
   desenvolvimento do módulo passthrough (Etapa 1). São independentes.
```

---

## 8. Mapa rápido (TL;DR)

```text
- Sem tiers comerciais: classes por REQUISITO TEMPORAL (crítico-com-deadline vs best-effort).
- Múltiplos fluxos críticos com deadlines diferentes — problema que a GCL foi feita p/ resolver.
- Ponto de inserção:  executeFAR:farForwardUAction -> [SliceTAS] -> .rtr   (confirmado)
- O gap é real:        pipeline só faz policing por taxa; zero gate temporal (confirmado)
- Inspiração KeepON:   anel = base de tempo por cadência de egress, p/ não depender de PTP
- Dummy:               marcado, drop no 1º hop controlado, sem corromper CRC
- Esforço:             módulo BESS C++ userspace, ~centenas de linhas, sem driver
- Medição:             payload-timestamp (sobrevive ao decap) + fluxo por IP interno
- Build incremental:   Etapas 0→6, cada uma funcional e reversível
- Faltam p/ decisão pura: upf.jsonc, core/modules, parser.py, ports.py, show tc/worker
```
