# Raw Memory Benchmark Report — `longmemeval-m` (hub_retrieval+semantic+rerank)

- **Engine**: `raw-memory-v0.10-lme-m`
- **Questions**: `470` scored / `500` total (`30` abstention `_abs` tracked separately)
- **Latency**: p50=`12711.91 ms`, p95=`20882.50 ms`, wall=`53751.88 s`

## Overall Metrics (Session-Level & Turn-Level Retrieval)

| Sess R@1 | Sess R@5 | Sess R@10 | Sess All-R@5 | Sess NDCG@5 | Turn R@5 | Turn R@10 | Turn NDCG@5 | Ans-Cov@5 |
| ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| 78.3% | 93.2% | 95.5% | 78.5% | 81.8% | 85.1% | 90.4% | 67.6% | 61.3% |

## Breakdown by Official LongMemEval Pillar

| Question Type | N | Sess R@1 | Sess R@5 | Sess All-R@5 | Sess NDCG@5 | Turn R@5 | Turn NDCG@5 | Ans-Cov@5 |
| :--- | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| `knowledge-update` | 72 | 94.4% | 100.0% | 97.2% | 95.4% | 98.6% | 82.0% | 87.5% |
| `multi-session` | 121 | 78.5% | 95.0% | 64.5% | 78.0% | 88.4% | 62.1% | 50.4% |
| `single-session-assistant` | 56 | 98.2% | 100.0% | 100.0% | 99.3% | 87.5% | 77.9% | 91.1% |
| `single-session-preference` | 30 | 30.0% | 73.3% | 73.3% | 53.5% | 46.7% | 29.9% | 0.0% |
| `single-session-user` | 64 | 75.0% | 93.8% | 93.8% | 85.8% | 92.2% | 85.6% | 92.2% |
| `temporal-reasoning` | 127 | 73.2% | 89.0% | 65.3% | 74.4% | 78.7% | 59.9% | 42.5% |

**Abstention (`_abs`, N=30)**: Refuting-session R@5=`90.0%`, R@10=`93.3%`, zero-hit rate=`0.0%`

## Sample Failure Cases (Top 8 for Debugging)

- **`[single-session-user]` `118b2229`** (`miss_at_5`): *How long is my daily commute to work?* (gold=['answer_40a90d51'], got=['4d2c2c88_1', '4524c250_2', '4f3b36d4_7'])
- **`[single-session-user]` `5d3d2817`** (`miss_at_5`): *What was my previous occupation?* (gold=['answer_235eb6fb'], got=['ultrachat_86122', 'a15fe646', 'sharegpt_NYTjlfE_0'])
- **`[single-session-user]` `726462e0`** (`miss_at_5`): *What was the discount I got on my first purchase from the new clothing brand?* (gold=['answer_f38f679b'], got=['9b45e884', '86e069f0', 'c04c626c_2'])
- **`[single-session-user]` `d52b4f67`** (`miss_at_5`): *Where did I attend my cousin's wedding?* (gold=['answer_0df6aa4b'], got=['e72acbf9_3', '1e2feff5', 'e9c1ef4b_1'])
- **`[multi-session]` `d3ab962e`** (`miss_at_5`): *What is the total distance of the hikes I did on two consecutive weekends?* (gold=['answer_5237bb0b_1', 'answer_5237bb0b_2'], got=['d2fee04d', 'b807492f_1', 'd82e4af9_2'])
- **`[multi-session]` `92a0aa75`** (`miss_at_5`): *How long have I been working in my current role?* (gold=['answer_6cb8f792_1', 'answer_6cb8f792_2'], got=['2fd5e208', '936b0969_3', '2a0c336c'])
- **`[multi-session]` `c18a7dc8`** (`miss_at_5`): *How many years older am I than when I graduated from college?* (gold=['answer_2e2085fa_1', 'answer_2e2085fa_2'], got=['69811d4a', 'cf021b36_3', 'sharegpt_KILkkOY_0'])
- **`[multi-session]` `8e91e7d9`** (`miss_at_5`): *What is the total number of siblings I have?* (gold=['answer_477ae455_1', 'answer_477ae455_2'], got=['fa526fc0_2', '05b84f71_3', 'd810a3bd_1'])
