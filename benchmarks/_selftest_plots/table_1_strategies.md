| Strategy | Scoring Rule | Key Parameters | Cache / HITL |
|---|---|---|---|
| B1 | Round-Robin | cyclic agent index | off / off |
| B2 | Load-First | argmax free slots | off / off |
| B3 | Capability-Greedy | argmax Cap(a,n) | off / off |
| Ours | 4D weighted score | w_cap=0.40, w_rep=0.25, w_load=0.25, w_sem=0.10; theta=0.60; EWMA alpha=0.2; L0-L3 | off / off |
| Common | Fairness settings | frozen DAG, temp=0.2, thinking=disabled, max_retries=3, 1P/1D/2C/1T/1DR | off / off |
