# Raw Memory Benchmark Report — `longmemeval-m` (hub_retrieval+semantic+rerank)

- **Engine**: `raw-memory-v0.10-lme-m`
- **Questions**: `10` scored / `10` total
- **Latency**: p50=`11192.83 ms`, p95=`15093.76 ms`, wall=`862.31 s`

## Overall Metrics (Session-Level & Turn-Level Retrieval)

| Sess R@1 | Sess R@5 | Sess R@10 | Sess All-R@5 | Sess NDCG@5 | Turn R@5 | Turn R@10 | Turn NDCG@5 | Ans-Cov@5 |
| ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| 100.0% | 100.0% | 100.0% | 100.0% | 100.0% | 80.0% | 100.0% | 71.3% | 80.0% |

## Breakdown by Official LongMemEval Pillar

| Question Type | N | Sess R@1 | Sess R@5 | Sess All-R@5 | Sess NDCG@5 | Turn R@5 | Turn NDCG@5 | Ans-Cov@5 |
| :--- | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| `single-session-assistant` | 10 | 100.0% | 100.0% | 100.0% | 100.0% | 80.0% | 71.3% | 80.0% |
