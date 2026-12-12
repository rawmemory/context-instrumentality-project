# Raw Memory Benchmark Report — `locomo` (self_curated+semantic+rerank)

- **Engine**: `raw-memory-v0.10-self-curated`
- **Questions**: `1982` scored / `1986` total
- **Latency**: p50=`1313.62 ms`, p95=`2540.28 ms`, wall=`3003.31 s`

## Overall Metrics

| R@1 | R@5 | R@10 | All-R@5 | All-R@10 | NDCG@5 | NDCG@10 | MRR | Ans-Cov@5 | Ans-Cov@10 |
| ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| 57.6% | 83.5% | 89.8% | 72.6% | 79.7% | 68.1% | 70.5% | 68.7% | 61.5% | 68.6% |

## Breakdown by Category

| Category | N | R@1 | R@5 | R@10 | All-R@5 | NDCG@5 | MRR | Ans-Cov@5 |
| :--- | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| `adversarial` | 446 | 54.3% | 85.7% | 92.8% | 85.0% | 71.0% | 67.5% | 85.7% |
| `multi_hop` | 282 | 48.9% | 76.6% | 84.8% | 20.6% | 45.5% | 61.1% | 24.8% |
| `open_domain` | 92 | 25.0% | 56.5% | 65.2% | 35.9% | 35.7% | 38.3% | 10.9% |
| `single_hop` | 841 | 63.5% | 88.5% | 93.7% | 86.4% | 76.5% | 74.2% | 67.9% |
| `temporal` | 321 | 63.9% | 81.3% | 86.6% | 75.4% | 71.2% | 71.5% | 57.6% |

## Sample Failure Cases (Top 8 for Debugging)

- **`[temporal]` `conv-26#q1`** (`miss_at_5`): *When did Melanie paint a sunrise?* (gold=['D1:12'], got=['D1:14', 'D8:6', 'D17:14'])
- **`[multi_hop]` `conv-26#q4`** (`miss_at_5`): *What is Caroline's identity?* (gold=['D1:5'], got=['D11:12', 'D13:13', 'D13:15'])
- **`[open_domain]` `conv-26#q27`** (`miss_at_5`): *Would Caroline pursue writing as a career option?* (gold=['D7:5', 'D7:9'], got=['D1:9', 'D7:7', 'D1:11'])
- **`[multi_hop]` `conv-26#q34`** (`miss_at_5`): *What events has Caroline participated in to help children?* (gold=['D3:3', 'D9:2'], got=['D11:2', 'D6:4', 'D2:3'])
- **`[multi_hop]` `conv-26#q38`** (`miss_at_5`): *What activities has Melanie done with her family?* (gold=['D1:18', 'D3:14', 'D6:4', 'D8:4', 'D8:6', 'D9:1'], got=['D3:22', 'D8:33', 'D4:10'])
- **`[open_domain]` `conv-26#q42`** (`miss_at_5`): *Would Melanie be more interested in going to a national park or a theme park?* (gold=['D10:12', 'D10:14'], got=['D15:2', 'D8:34', 'D15:3'])
- **`[multi_hop]` `conv-26#q43`** (`miss_at_5`): *What kind of art does Caroline make?* (gold=['D11:12', 'D11:8', 'D9:14'], got=['D13:11', 'D16:5', 'D14:25'])
- **`[multi_hop]` `conv-26#q55`** (`miss_at_5`): *What subject have Caroline and Melanie both painted?* (gold=['D14:5', 'D8:6'], got=['D8:8', 'D14:30', 'D17:14'])
