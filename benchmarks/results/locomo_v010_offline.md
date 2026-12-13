# locomo-self-curated · Offline reader diagnostics

**Independent grading is pending.** Exact match and token F1 measure lexical overlap. They cannot establish semantic correctness or successful abstention.

All 492 questions have answers. The reader requested a second stage on 62 questions. Usage includes 1,875,300 prompt and 25,999 completion tokens.

## Retrieval and context size

Among 392 answerable questions the first five results contain supporting evidence for 305, and the first ten for 327.
Estimated history size falls from 11,840,477 to 932,847 tokens across all 492 questions (92.12% smaller). The estimate uses characters divided by four. Actual prompt counts also include instructions, questions and follow-up calls.

## Answerable questions

The last four columns exclude abstention and adversarial items. A hit means the initial top ten contained supporting context. The reader may have performed further retrieval.

| Group | All | Answerable | Second read | Hit at 10 | Exact matches | Mean token F1 | Zero overlap |
| --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| Overall | 492 | 392 | 62 | 327 | 20 | 0.28684 | 65 |
| adversarial | 100 | 0 | 28 | — | — | — | — |
| multi hop | 100 | 100 | 6 | 83 | 4 | 0.24875 | 16 |
| open domain | 92 | 92 | 17 | 56 | 2 | 0.12409 | 34 |
| single hop | 100 | 100 | 2 | 92 | 9 | 0.38872 | 4 |
| temporal | 100 | 100 | 9 | 96 | 5 | 0.37277 | 11 |
| positive hit at 10 | 327 | 327 | 28 | 327 | 18 | 0.31693 | 43 |
| positive miss at 10 | 65 | 65 | 6 | 0 | 2 | 0.13547 | 22 |

## Verification

The source audit matched 492 items. Reader identifiers passed the blindness check. The complete checkpoint matches the published answers. The companion JSON contains the artifact digests and stage signature.
