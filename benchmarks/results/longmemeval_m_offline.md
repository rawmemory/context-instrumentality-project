# longmemeval-m · Offline reader diagnostics

**Independent grading is pending.** Exact match and token F1 measure lexical overlap. They cannot establish semantic correctness or successful abstention.

All 500 questions have answers. The reader requested a second stage on 0 questions. Usage includes 4,851,688 prompt and 32,141 completion tokens.

## Retrieval and context size

Among 470 answerable questions the first five results contain supporting evidence for 438, and the first ten for 450.
Estimated history size falls from 637,499,191 to 5,215,890 tokens across all 500 questions (99.18% smaller). The estimate uses characters divided by four. Actual prompt counts also include instructions, questions and follow-up calls.

## Answerable questions

The last four columns exclude abstention and adversarial items. A hit means the initial top ten contained supporting context. The reader may have performed further retrieval.

| Group | All | Answerable | Second read | Hit at 10 | Exact matches | Mean token F1 | Zero overlap |
| --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| Overall | 500 | 470 | 0 | 450 | 1 | 0.14979 | 116 |
| knowledge-update | 78 | 72 | 0 | 72 | 0 | 0.15259 | 14 |
| multi-session | 133 | 121 | 0 | 118 | 0 | 0.05249 | 64 |
| single-session-assistant | 56 | 56 | 0 | 56 | 1 | 0.39062 | 2 |
| single-session-preference | 30 | 30 | 0 | 24 | 0 | 0.18522 | 0 |
| single-session-user | 70 | 64 | 0 | 62 | 0 | 0.17783 | 16 |
| temporal-reasoning | 133 | 127 | 0 | 118 | 0 | 0.11223 | 20 |
| positive hit at 10 | 450 | 450 | 0 | 450 | 1 | 0.15348 | 106 |
| positive miss at 10 | 20 | 20 | 0 | 0 | 0 | 0.06688 | 10 |

## Verification

The source audit matched 500 items. Reader identifiers passed the blindness check. The complete checkpoint matches the published answers. The companion JSON contains the artifact digests and stage signature.
