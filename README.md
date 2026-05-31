# UPF como Time-Aware Shaper: Enforcement de Timing Determinístico no Egress de um User Plane Programável

Direção de pesquisa que parte do KeepON (NSDI'26) mas ataca um espaço que **ainda não está preenchido**: o 3GPP padronizou *que* o UPF deve traduzir TSN (via NW-TT), mas deixou em aberto *como* fazer enforcement de timing real no egress. Este trabalho coloca um **Time-Aware Shaper (802.1Qbv-style) dentro do UPF programável (BESS/DPDK)**, com a Mellanox como infraestrutura de medição.

---

## 0. O que mudou em relação a versões anteriores deste documento

```text
FORA:
- DQN / DQN-LS  → era de um testbed antigo; não faz parte deste trabalho. Removido.
- "Ring DMA no UPF"  → artefato do KeepON (eles controlam o driver de NIC).
                       Com Mellanox em DPDK/PMD no BESS, o driver de kernel NEM está no
                       caminho dos pacotes. O conceito que transfere é "filas por slice +
                       gate temporal", NÃO o ring. Removido.
- Migrar para NIC padrão  → a novidade "hardware independence" é a do KeepON, não a sua.
                            O UPF é servidor de operadora; ninguém liga se tem Mellanox.
                            FIQUE na Mellanox.

DENTRO:
- UPF = Time-Aware Shaper (TAS / 802.1Qbv) no egress, por slice.
- Posicionamento como ALTERNATIVA/preenchimento da caixa-preta do NW-TT, não implementação dele.
- Mellanox como medição (timestamp HW) + TRex como gerador/saturador do gargalo.
```

---

## 1. O gap real (por que isto ainda não existe)

O 3GPP (Release 16) modela o 5G inteiro como **uma bridge TSN virtual**, com dois tradutores nas pontas: **DS-TT** (lado UE) e **NW-TT** (lado UPF). O **NW-TT** é o pedaço do UPF que fala TSN com o mundo externo.

Mas o que o padrão de fato especificou para o NW-TT é:

```text
- Sincronização de tempo: carimbar timestamps gPTP, agir como transparent clock (802.1AS).
- Mapeamento de QoS: derivar MFBR/GFBR a partir de info PSFP vinda do CNC.
```

E o padrão é explícito: **a funcionalidade NW-TT de user plane não é obrigatória no UPF** — "pode coexistir, mas não é exigida". Ou seja, o 3GPP diz *"o UPF deve traduzir TSN"* mas **não diz como fazer enforcement de timing (gate scheduling) no egress**. Isso é caixa-preta.

Por que ninguém preencheu essa caixa? Porque a literatura assume o lado errado como gargalo:

```text
- Consenso na área: "o RAN é o gargalo dentro da bridge."
- Logo, ~toda pesquisa 5G-TSN scheduling foca no ESCALONADOR DE RÁDIO
  (pré-alocar grants para fluxos periódicos, alinhar com TAS no rádio).
- O segmento Ethernet/N6 (egress do UPF) é tratado como "trivial / já resolvido".

- UPFs implementados (free5gc, UPG-VPP, trabalhos eBPF/XDP, Cable) focam em
  THROUGHPUT e LATÊNCIA MÉDIA, com QoS por prioridade — NÃO em gate scheduling
  time-aware com enforcement no egress.
```

**A inversão que define este trabalho:** você assume o rádio coberto (O-RAN) e pergunta o oposto do consenso — *e se o egress do UPF NÃO for trivial sob contenção entre slices, e precisar de enforcement de timing real, não só de QoS por taxa?*

```text
Não encontrado na literatura: UPF que implemente TAS-style gate enforcement por slice
no egress, como mecanismo de plano de dados real. Este é o espaço aberto.
```

---

## 2. Premissa de fronteira (declarar como escopo)

```text
[ UE ] --rádio (Uu)--> [ O-RAN: gNB + fronthaul ] --N3 (GTP-U)--> [ UPF ] --N6 (Eth)--> [ DN / TSN ]
   \________ assumido determinístico via O-RAN (PREMISSA) ________/      \__ domínio DESTE trabalho __/
```

- **UE→UPF:** assumido timing-controlado via O-RAN (grants de rádio, eCPRI/PTP no fronthaul). Premissa, não resultado.
- **UPF→DN (egress N6):** sob seu controle. O UPF clássico só faz QER/MBR (taxa), não timing. Sob contenção, o slice crítico sofre jitter e deadline miss mesmo com MBR.

Por que isso legitima o UPF como endpoint: com o rádio assumido determinístico, o **UPF-egress-N6 é o originador do tráfego no domínio TSN a jusante** — estruturalmente equivalente ao *talker* do KeepON. O UPF é o time-aware shaper em nome do UE, no único segmento onde TAS sobre Ethernet faz sentido.

> Limitação a declarar: sincronização de relógio entre o domínio RAN e o schedule N6 é trabalho futuro. O determinismo é medido **a partir do egress do UPF**.

---

## 3. O que transfere do KeepON (e o que NÃO)

| Ideia KeepON | Vai para o UPF? | Forma no UPF |
|---|---|---|
| Determinismo de TX na origem | Sim (conceito) | UPF-egress-N6 como origem no domínio TSN |
| Continuous-Pacing PMD + dummies | **Não** | Sem dummies/CRC corrompido no N6; risco de FCS em HW; desnecessário p/ deadlines de ms |
| Ring DMA + inserção por reposição | **Não** | Mellanox em DPDK; driver fora do caminho. Vira: filas por slice + gate temporal |
| EPHC (relógio por contagem de pkt) | **Não** | Use relógio PTP do host + timestamp HW da Mellanox |
| Isolamento por partição de ring | Sim (reinterpretado) | Filas/classes por slice (TEID/QFI/UE-IP) no BESS |
| Granularidade 8 ns | **Não alegar** | Scheduler de software = dezenas–centenas de ns. Suficiente p/ ms; NÃO é TSN HW |

**Resumo:** transfere-se a *posição* (UPF = endpoint determinístico do N6) e a *abstração* (gate temporal por slice). Não se transfere a *implementação* (pacing de NIC + dummies + ring).

---

## 4. Mecanismo proposto: TAS-UPF (módulo no BESS)

```text
   N3 (GTP-U)                          UPF (BESS, Mellanox/DPDK PMD)                       N6 (Ethernet)
  ───────────►  [Decap GTP-U] → [PDR/FAR] → [QER/MBR] → [SliceClassifier] → [ TAS-UPF ] → [PMD TX] ──►
                                              (taxa)      (TEID/QFI/UE-IP)   (gate por slice)
                                                                                  │
                                                                          [ GCL por slice ]
                                                                          gate Gold aberto em janelas reservadas
                                                                          Silver/Bronze em janelas residuais
                                                                          Noise capado/atrasado sob pressão

   Medição:  TRex satura o gargalo N6  |  receptor com timestamp HW (Mellanox/i210) mede PDV/jitter por slice
```

Componentes:

```text
1. SliceClassifier  — classifica pós-decap por TEID/QFI/UE-IP em classes (Gold/Silver/Bronze/Noise).
2. TAS-UPF          — Time-Aware Shaper: cada classe tem um "gate" controlado por uma Gate Control
                      List (GCL) cíclica. Gold transmite só em janelas reservadas; demais no residual.
                      É o 802.1Qbv trazido para dentro da pipeline do UPF, em software.
3. GCL builder      — gera a GCL a partir de período/deadline de cada slice (offline ou via PFCP online).
4. Medição          — TRex gera os slices GTP-U e satura N6; receptor com timestamp HW mede o egress.
```

Nota sobre granularidade: o TAS-UPF opera no ritmo do poll loop do BESS/DPDK (dezenas–centenas de ns). Isso é ordens de magnitude pior que os 3.7 ns do KeepON, e tudo bem — slices móveis têm deadlines de ms. A alegação é **"timing-aware / TAS-style determinism no plano de dados móvel"**, jamais "garantia TSN de hardware".

---

## 5. Baselines (progressão limpa, sem DQN)

```text
B0  UPF default        — forwarding pós-decap + QER. Mostra custo de não reservar timing.
B1  MBR fixo           — taxas estáticas por slice. Mostra que taxa não garante timing sob burst.
B2  Prioridade estrita — strict-priority/WRR por slice (sem gate temporal). Melhor que MBR, mas
                         ainda sem isolamento temporal — baseline-chave: separa "prioridade" de "timing".
B3  HW-assisted        — SO_TXTIME/ETF/TAPRIO ou scheduling da Mellanox, se disponível no caminho.
                         Comparação contra timing assistido por hardware.
B4  NW-TT conceitual   — mapeamento QoS estilo 3GPP (MFBR/GFBR via PSFP), SEM gate enforcement.
                         Baseline que representa "o que o padrão entrega hoje".
P   TAS-UPF (proposto) — gate temporal por slice (802.1Qbv) no egress do UPF.
                         Mostra o ganho do enforcement de TIMING que o padrão deixou em aberto.
```

O par **B2 vs P** é o experimento que prova a tese: prioridade refinada não dá isolamento temporal; só o gate temporal dá. O par **B4 vs P** é o argumento contra o estado da arte (o que o NW-TT entrega vs. o que falta).

---

## 6. Métricas

```text
Slice crítico:  shortage Gold, throughput Gold, PDV Gold, jitter inter-chegada Gold,
                deadline miss ratio, slot/gate violation ratio
Sistema:        utilização N6, throughput não-Gold, fairness entre não-críticos,
                overhead do TAS-UPF (CPU do core de poll), latência da pipeline BESS,
                latência de reconfiguração de GCL via PFCP
Determinismo:   p99/max jitter, spike de atraso por burst, tempo de recuperação pós-burst
```

> Honestidade de medição: reporte a granularidade real do poll loop. Use timestamp HW da Mellanox/i210 no receptor para PDV/jitter no N6. Não compare contra os 3.7 ns do KeepON — domínios e granularidades diferentes.

---

## 7. Plano de implementação

```text
Fase 1 — Medir o gargalo (sem código novo de scheduling)
  TRex gera 4 slices GTP-U; satura N6; mede jitter/PDV por slice no egress sob contenção.
  Compara B0/B1/B2. → prova que MBR e prioridade NÃO resolvem timing. (motivação do paper)

Fase 2 — TAS-UPF no BESS (a contribuição)
  módulo SliceClassifier + módulo de gate por classe + GCL cíclica.
  Gold em janelas reservadas; residual p/ demais; Noise capado sob pressão.
  → primeiro TAS-style enforcement no egress de um UPF programável.

Fase 3 — GCL dinâmica via PFCP
  reconfigurar a GCL online via pfcpsim/pfcpctl (mudar reserva sem derrubar sessão).
  → UPF que ajusta o schedule de timing em tempo de execução.

Fase 4 — (opcional) comparação contra NW-TT conceitual / HW-assisted
  modelar B4; comparar contra scheduling da Mellanox se estiver no caminho DPDK.
```

---

## 8. Riscos e mitigações

```text
R1  Alegar "garantia TSN HW"        → use "TAS-style timing-aware enforcement no plano de dados".
R2  Premissa O-RAN questionada       → escopo declarado; mede-se a partir do egress UPF.
R3  Granularidade de software        → reporte poll loop; argumente suficiência p/ deadlines de ms.
R4  "Já existe NW-TT"                 → NW-TT especifica sync+QoS, NÃO gate enforcement no egress
                                        (não obrigatório no UPF). Seu mecanismo preenche essa lacuna.
R5  Mellanox em DPDK → driver de kernel fora do caminho
                                     → por isso o mecanismo é módulo BESS, não driver. (vantagem, não bug)
R6  Confundir DL/UL                   → fixe a direção; egress N6 (UL) é o foco; UPF como originador no DN.
```

---

## 9. Título e contribuições

**Título sugerido:**
```text
TAS-UPF: Trazendo o Time-Aware Shaper para Dentro do User Plane Programável 5G
```
Alternativo:
```text
Preenchendo a Caixa-Preta do NW-TT: Enforcement de Timing Determinístico
por Slice no Egress de um UPF Programável
```

**Contribuições:**
```text
1. Identificação do gap: o NW-TT do 3GPP especifica sincronização e mapeamento de QoS,
   mas deixa o enforcement de timing no egress do UPF como caixa-preta opcional.
2. Inversão do consenso: a literatura 5G-TSN assume o rádio como gargalo; este trabalho
   mostra que o egress do UPF precisa de enforcement de TIMING (não só QoS) sob contenção.
3. TAS-UPF: um Time-Aware Shaper (802.1Qbv-style) implementado na pipeline do BESS/DPDK,
   com gate por slice classificado por TEID/QFI/UE-IP — sem ring de NIC, sem modificar driver.
4. GCL reconfigurável online via PFCP.
5. Avaliação em testbed (TRex + BESS-UPF + Mellanox para timestamp HW), com o par B2-vs-P
   (prioridade vs. gate temporal) provando que só o timing dá isolamento determinístico.
```

---

## 10. Recomendação final

```text
- NÃO transponha KeepON para o UE (rádio não tem controle de egresso; O-RAN cobre isso).
- NÃO use ring de NIC nem dummies — Mellanox está em DPDK, driver fora do caminho.
- FIQUE na Mellanox: use para timestamp HW e saturar o gargalo com TRex.
- A novidade não é "UPF como bridge TSN" (padronizado e vago) — é o ENFORCEMENT DE TIMING
  (TAS/gate por slice) que o NW-TT deixou em aberto, implementado na pipeline do BESS.
- Experimento decisivo: B2 (prioridade) vs P (gate temporal). Se o gate ganha em PDV/deadline
  sob burst, a tese está provada.
- Alegação sempre em "TAS-style timing-aware", nunca "garantia TSN de hardware".
```
