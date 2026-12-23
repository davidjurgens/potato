# Standard Survey Instruments Library

Potato includes 58 survey instruments for prestudy and poststudy phases: 50 published scales (personality, mental health screening, affect, social attitudes, short forms) and 8 demographic modules taken from national surveys. Three of them, the TIPI, the WHO-5 and the MFQ-2, also come in published translations; see [Translations](#translations).

Every instrument records its licence and how its wording was checked. In December 2026 each scale's items, response options, scoring and citation were compared against the developers' own form or paper. Errors found were corrected: wrong DOIs, score bands no source publishes, a scrambled reverse key, and items from an unpublished version. The columns below say, per instrument, what the wording was checked against and what its licence allows. Some instruments are proprietary or non-commercial; read [Licences](#licences) before you publish a study that uses them.

## Quick Start

Use a standard instrument in your config by specifying its ID:

```yaml
phases:
  order: [consent, prestudy, annotation, poststudy]

  prestudy:
    type: prestudy
    instrument: "tipi"  # 10-item personality questionnaire

  poststudy:
    type: poststudy
    instrument: "phq-9"  # 9-item depression screening
```

The page shows the instrument's instructions first, in a block across the
full width, then its questions.

## Available Instruments

### Personality (7 instruments)

| ID | Name | Items | Licence | Wording checked against | Description |
|----|------|-------|---------|-------------------------|-------------|
| `bfi-2` | Big Five Inventory-2 | 60 | Non-commercial only | Partly | Comprehensive Big Five personality assessment |
| `ipip-neo-120` | IPIP-NEO-120 | 120 | Public domain | Source | Big Five domains and their 30 facets, four items each |
| `tipi` | Ten-Item Personality Inventory | 10 | Free | Source | Ultra-brief Big Five personality measure |
| `pvq-ess` | Portrait Values Questionnaire (ESS) | 21 | Not stated | Source | Human values assessment from European Social Survey |
| `nfc` | Need for Cognition Scale | 18 | Non-commercial only | Not checked | Tendency to engage in and enjoy thinking |
| `ztpi` | Zimbardo Time Perspective Inventory | 56 | Not stated | Secondary copy | Time perspective and temporal orientation |
| `gse` | General Self-Efficacy Scale | 10 | Free | Partly | Perceived self-efficacy in coping with daily hassles |

### Mental Health & Well-being (13 instruments)

| ID | Name | Items | Licence | Wording checked against | Description |
|----|------|-------|---------|-------------------------|-------------|
| `phq-9` | Patient Health Questionnaire-9 | 9 | Free | Source | Depression screening and severity measure |
| `gad-7` | Generalized Anxiety Disorder-7 | 7 | Free | Source | Anxiety screening and severity measure |
| `k6` | Kessler Psychological Distress Scale (K6) | 6 | Not stated | Secondary copy | Brief psychological distress screening |
| `k10` | Kessler Psychological Distress Scale (K10) | 10 | Not stated | Not checked | Psychological distress screening |
| `ces-d` | Center for Epidemiologic Studies Depression Scale | 20 | Not stated | Source | Depression symptom assessment for general population |
| `pss-10` | Perceived Stress Scale | 10 | Permission needed | Source | Perception of stress in the last month |
| `brs` | Brief Resilience Scale | 6 | Not stated | Secondary copy | Ability to bounce back from stress |
| `swls` | Satisfaction With Life Scale | 5 | Non-commercial only | Source | Global cognitive judgments of life satisfaction |
| `shs` | Subjective Happiness Scale | 4 | Non-commercial only | Source | Global subjective happiness assessment |
| `who-5` | WHO Well-Being Index | 5 | Non-commercial only | Source | Positive psychological well-being measure |
| `ghq-12` | General Health Questionnaire-12 | 12 | Proprietary | Not checked | Psychiatric morbidity screening |
| `sias` | Social Interaction Anxiety Scale | 20 | Not stated | Secondary copy | Anxiety in social interaction situations |
| `pcl-5` | PTSD Checklist for DSM-5 | 20 | Public domain | Source | Severity of the 20 DSM-5 PTSD symptoms over the past month |

### Affect & Emotion (2 instruments)

| ID | Name | Items | Licence | Wording checked against | Description |
|----|------|-------|---------|-------------------------|-------------|
| `panas` | Positive and Negative Affect Schedule | 20 | Not stated | Source | Positive and negative emotional states |
| `iri` | Interpersonal Reactivity Index | 28 | Not stated | Secondary copy | Multidimensional empathy measure |

### Self-Concept & Social (6 instruments)

| ID | Name | Items | Licence | Wording checked against | Description |
|----|------|-------|---------|-------------------------|-------------|
| `rse` | Rosenberg Self-Esteem Scale | 10 | Public domain | Source | Global self-esteem measure |
| `ucla-loneliness` | UCLA Loneliness Scale (Version 3) | 20 | Not stated | Secondary copy | Subjective feelings of loneliness |
| `mos-ss` | MOS Social Support Survey | 19 | Non-commercial only | Source | Perceived social support availability |
| `macarthur-ladder` | MacArthur Scale of Subjective Social Status | 1 | Not stated | Secondary copy | Perceived social status relative to others |
| `ios` | Inclusion of Other in Self Scale | 1 | Not stated | Secondary copy | Interpersonal closeness and connectedness |
| `cses` | Collective Self-Esteem Scale | 16 | Not stated | Source | Self-esteem derived from group memberships |

### Social/Political Attitudes (9 instruments)

| ID | Name | Items | Licence | Wording checked against | Description |
|----|------|-------|---------|-------------------------|-------------|
| `sdo-7` | Social Dominance Orientation Scale | 16 | Not stated | Source | Preference for group-based hierarchy |
| `rwa` | Right-Wing Authoritarianism Scale | 22 | Not stated | Source | Authoritarian attitudes (20 scored items and 2 warm-ups) |
| `mfq` | Moral Foundations Questionnaire | 32 | Not stated | Source | Moral reasoning across five foundations (30 scored items and 2 catch items) |
| `mfq-2` | Moral Foundations Questionnaire-2 | 36 | Free (CC BY 4.0) | Source | Moral reasoning across six foundations, with Equality and Proportionality in place of Fairness |
| `trust-ess` | Social Trust Scale (ESS) | 3 | Not stated | Source | Generalized social trust from European Social Survey |
| `rotter-trust` | Interpersonal Trust Scale | 25 | Not stated | Secondary copy | Generalized expectancy of trust in others |
| `eds` | Everyday Discrimination Scale | 9 | Free | Source | Day-to-day experiences of discrimination |
| `political-efficacy` | Political Efficacy (ANES) | 4 | Not stated | Source | Internal and external political efficacy |
| `rci-10` | Religious Commitment Inventory-10 | 10 | Not stated | Source | Intrapersonal and interpersonal religious commitment |

### Response Style (1 instrument)

| ID | Name | Items | Licence | Wording checked against | Description |
|----|------|-------|---------|-------------------------|-------------|
| `mc-sds` | Marlowe-Crowne Social Desirability Scale | 33 | Not stated | Source | Tendency to give socially desirable responses |

### Short-Form Instruments (12 instruments)

Ultra-brief versions of common instruments for time-constrained studies:

| ID | Name | Items | Licence | Wording checked against | Description |
|----|------|-------|---------|-------------------------|-------------|
| `bfi-10` | Big Five Inventory-10 | 10 | Not stated | Source | Ultra-brief 10-item Big Five personality measure |
| `mini-ipip` | Mini-IPIP | 20 | Public domain | Source | 20-item short form of the 50-item IPIP-FFM |
| `phq-2` | Patient Health Questionnaire-2 | 2 | Free | Source | Ultra-brief depression screening |
| `gad-2` | Generalized Anxiety Disorder-2 | 2 | Free | Source | Ultra-brief anxiety screening |
| `pss-4` | Perceived Stress Scale-4 | 4 | Permission needed | Source | Ultra-brief perceived stress measure |
| `ucla-loneliness-3` | UCLA Loneliness Scale-3 | 3 | Not stated | Source | Ultra-brief loneliness screening |
| `grips` | General Risk Propensity Scale (GRiPS) | 8 | Non-commercial only | Source | General tendency to take risks |
| `mfq-20` | Moral Foundations Questionnaire-20 | 22 | Not stated | Source | Short form of the MFQ (20 scored items and 2 catch items) |
| `sdo-7-short` | SDO7(s) Short Form | 8 | Not stated | Source | Brief measure of social dominance orientation |
| `rwa-short` | Very Short Authoritarianism Scale (VSA) | 6 | Free | Source | Very short right-wing authoritarianism measure |
| `bscs` | Brief Self-Control Scale | 13 | Not stated | Secondary copy | Brief measure of dispositional self-control |
| `srh` | Single-Item Self-Rated Health | 1 | Not stated | Source | Single-item global health status measure |

### Demographic Batteries (8 instruments)

Standard demographic question sets from major surveys:

| ID | Name | Items | Licence | Wording checked against | Description |
|----|------|-------|---------|-------------------------|-------------|
| `anes-demographics` | ANES Demographic Battery | 27 | Not stated | Source | Political identity and demographics, verbatim from the ANES 2020 Time Series questionnaire |
| `gss-demographics` | GSS Core Demographics | 32 | Permission needed | Source | Core demographics, verbatim from the GSS 2024 Ballot 1 questionnaire |
| `ess-demographics` | ESS Core Demographics Module | 12 | Free | Source | Core demographics, verbatim from the ESS Round 10 source questionnaire (UK country-specific items) |
| `wvs-demographics` | World Values Survey Demographics | 12 | Not stated | Source | Demographics, verbatim from the WVS Wave 7 master questionnaire |
| `hrs-ses` | Health and Retirement Study SES Module | 34 | Not stated | Source | Demographic and socioeconomic items, verbatim from the HRS 2020 core questionnaire |
| `midus-demographics` | MIDUS Core Demographics | 17 | Not stated | Source | Demographics, verbatim from the MIDUS 2 Project 1 phone interview and self-administered questionnaire |
| `ipums-demographics` | IPUMS USA Demographics (ACS 2023 questions) | 29 | Public domain | Source | The ACS 2023 questions behind IPUMS USA variables, verbatim, with IPUMS variable names |
| `acs-demographics` | American Community Survey Demographics | 49 | Public domain | Source | Person and housing questions, verbatim from the 2023 ACS questionnaire |

## Using Multiple Instruments

Combine multiple instruments in a single phase:

```yaml
phases:
  poststudy:
    type: poststudy
    instruments:
      - "phq-9"
      - "gad-7"
      - "pss-10"
```

## Combining with Custom Questions

Add custom questions after instrument questions:

```yaml
phases:
  poststudy:
    type: poststudy
    instrument: "panas"
    file: surveys/demographics.json  # Appended after instrument
```

## Notes on three instruments

- **MFQ-2** (Atari et al., 2023) is the successor to the MFQ, and unlike the
  MFQ its authors release it under CC BY 4.0. Its English item 27 is worded
  as on the authors' form on OSF; the preprint's appendix words it
  differently, and the file's `verification.notes` quotes both.
- **PCL-5** has no score bands. The National Center for PTSD gives 31 to 33
  as a cut-off "across samples" and says to pick one for the population, so
  `scoring.interpretation_source` quotes the page instead of fixing a band.
- **IPIP-NEO-120** asks its items in Johnson's (2014) order, which cycles
  through the 30 facets four times. `scoring.subscales` holds the five
  domains and `scoring.facets` the 30 facets.

## Translations

A phase can show an instrument in one of its published translations:

```yaml
ui_language: de

phases:
  prestudy:
    type: prestudy
    instruments: ["tipi", "who-5"]
    instrument_language: de
```

`instrument_language` applies to every instrument in the phase. A tag
without a region or script picks the instrument's one translation in that
language: `pt` is `pt-PT` and `zh` is `zh-Hans`. `en`, `en-US` and any
other `en-` tag select the English originals. If an instrument in the
phase has no such translation, the config does not validate; Potato does not
fall back to English, because the page would then mix two languages.

A translation keeps the base instrument's question names, option names and
scoring, so answers from different languages sit in the same columns and
score the same way. Set `ui_language` to the same language, so that the
page's buttons match and Arabic runs right to left. `potato validate` notes
a mismatch, and a study whose `ui_language` has a translation it does not
use.

| Instrument | Languages | Translation licence | Validation paper |
|---|---|---|---|
| `tipi` | `de`, `it`, `ja`, `pt-PT`, `ru` | Free to use as far as Gosling's page knows, except `ru`: printed in a journal article with no reuse terms (`unknown`) | Each file's `translation_reference`: Muck et al. 2007 (de), Chiorri et al. 2014 (it), Oshio et al. 2012 (ja), Nunes et al. 2018 (pt-PT), Sergeeva et al. 2016 (ru) |
| `who-5` | `de`, `it`, `ja`, `pt-PT`, `ru`, `zh-Hans` | Non-commercial (the WHO page's CC BY-NC-SA 3.0). Each file also says it predates WHO's copyright and that WHO is not responsible for it | None listed with the files |
| `mfq-2` | `ar`, `es`, `fr`, `ja`, `ru`, `zh-Hans` | CC BY 4.0, the authors' OSF project | Atari et al. 2023, which used these translations |

Each translation is its own file, `<id>.<language>.json`, with its own
`licence`, `verification`, `translators` and `translation_reference`, and is
listed under its instrument's `translations` in `registry.json`. When a
config uses a translation whose terms are restrictive, the licence note names
the translation, not the English original.

Spanish and Chinese TIPI translations are not included. The Spanish version
with a validation paper prints no response options, and the validated
Chinese version prints only the items. The complete Chinese file on
Gosling's page repeats one option where another belongs.

## Using Demographic Batteries

Collect standardized demographics in prestudy:

```yaml
phases:
  prestudy:
    type: prestudy
    instruments:
      - "gss-demographics"  # Core demographics
      - "srh"               # Single health item
```

Each demographic module asks its source survey's questions word for word, with the source's full category lists and its skip pattern (party identification strength, religious attendance follow-ups and so on), done with `display_logic`. Each question names its source variable or question number in `source_variable`. Items the source does not ask the respondent, because an interviewer codes them or the survey derives them, are left out, and the module's `adaptation_notes` lists them. `ipums-demographics` asks the 2023 ACS questions behind the IPUMS USA variables it covers, since IPUMS harmonises data and has no questionnaire of its own.

The modules are long: the ACS module asks 49 questions. Use the one whose source your study compares against rather than several.

## Instrument File Format

Each instrument is stored as a JSON file with this structure:

```json
{
  "id": "phq-9",
  "name": "Patient Health Questionnaire-9",
  "short_name": "PHQ-9",
  "description": "A 9-item self-report measure...",
  "url": "https://www.phqscreeners.com/select-screener",
  "reference": "Kroenke, K., Spitzer, R. L., & Williams, J. B. (2001)...",
  "reference_url": "https://doi.org/10.1046/j.1525-1497.2001.016009606.x",
  "items_count": 9,
  "domains": ["mental_health", "depression"],
  "scoring": {
    "method": "sum",
    "range": [0, 27],
    "option_values": [0, 1, 2, 3],
    "interpretation": {"0-4": "Minimal depression", ...},
    "interpretation_source": "Kroenke, Spitzer & Williams (2001), Table 2."
  },
  "licence": {
    "terms": "free",
    "summary": "Official forms: \"No permission required to reproduce, translate, display or distribute.\"",
    "commercial_use": true,
    "permission_required": false,
    "source_url": "https://www.phqscreeners.com/select-screener",
    "verified": true
  },
  "verification": {
    "checked": "2026-12-23",
    "wording": "primary",
    "source_url": "https://www.phqscreeners.com/.../PHQ-9_English.pdf"
  },
  "instructions": "Over the last 2 weeks...",
  "questions": [
    {
      "name": "phq9_1",
      "description": "Little interest or pleasure...",
      "annotation_type": "radio",
      "labels": [...],
      "label_requirement": {"required": true}
    }
  ]
}
```

## API Reference

The survey instruments can also be accessed programmatically:

```python
from potato.survey_instruments import (
    get_registry,
    get_instrument,
    get_instrument_questions,
    instrument_page_schemes,
    available_languages,
    list_instruments,
    get_categories
)

# List all available instruments
instruments = list_instruments()

# List instruments by category
mental_health = list_instruments(category="mental_health")
short_forms = list_instruments(category="short_forms")
demographics = list_instruments(category="demographics")

# Get full instrument definition
phq9 = get_instrument("phq-9")
print(phq9["description"])

# Get just the questions (for annotation schemes)
questions = get_instrument_questions("tipi")

# A translation, and the languages an instrument has
german = get_instrument_questions("tipi", language="de")
available_languages("who-5")   # ['en', 'de', 'it', 'ja', 'pt-PT', 'ru', 'zh-Hans']

# What a phase page shows: the instructions block, then the questions
page = instrument_page_schemes("tipi", language="de")

# Get all categories
categories = get_categories()
```

## Adding Custom Instruments

To add a custom instrument:

1. Create a JSON file following the format above in `potato/survey_instruments/instruments/`,
   with its wording copied from the developers' form, a `licence` block and a
   `verification` block.
2. Register it in `potato/survey_instruments/registry.json`.

`tests/unit/test_survey_instrument_integrity.py` checks every file: citation
fields, the licence and verification blocks, item counts, scoring indices,
that the score range follows from the option values, and that any
interpretation bands name their source and neither overlap nor leave gaps.

The questions use standard Potato annotation types:
- `radio` - Single choice with labels. A label may carry an `image` (and an
  `image_alt` description) for pictorial response formats; the IOS scale's
  circle pictures use this.
- `likert` - Likert scale with min/max labels. Give `labels` named `"1"` to
  `"k"` with the source's anchors as `displayed_label` to show every anchor;
  the stored values stay `"1"` to `"k"`.
- `slider` - Numeric slider
- `textbox` - Free text input
- `pure_display` - A heading or instruction between questions, such as the
  MFQ's Part 2 stem. It has no item number.

## Scoring Information

Each published scale includes scoring metadata:

- `method`: `sum`, `mean`, `subscales`, `single_item` or `sum_multiply` (the WHO-5's raw sum times four).
- `reverse_items`, and `reverse` inside a subscale: items to reverse before scoring.
- `unscored_items`: items shown but not scored, such as the MFQ's catch items and the RWA scale's two warm-ups.
- `additional_items`: items scored only in an overall index (MOS-SS item 19).
- `option_values`: the score of each option, in the order the options are listed, where the source gives them (the WHO-5 scores its options 5 to 0).
- `methods`: alternatives where the source gives several (the GHQ-12's GHQ and Likert scoring).
- `range`: the score range those values produce.
- `interpretation`: score bands, only where a published source gives them, with `interpretation_source` naming it. Most scales have none: their developers treat the score as continuous, and some state that there is no cut-off.
- `note`: anything else the source says about scoring.

Item numbers count questions in order, starting at 1, and skip `pure_display` blocks.

Potato does not compute scores. The scoring metadata is there for your own analysis.

## Licences

Each instrument's `licence` block records its terms and where they are stated:

| `terms` | Meaning |
|---|---|
| `public_domain` | No copyright restriction (e.g. the RSE, the IPIP items) |
| `free` | Copyrighted, but its owners allow reproduction without asking (e.g. the PHQ-9, TIPI) |
| `free_non_commercial` | Free for non-commercial research only (e.g. the WHO-5, SWLS, BFI-2) |
| `permission_required` | Ask the owner first, even if permission is free (e.g. the PSS, GSS question wording) |
| `proprietary` | Sold or licensed by a publisher (the GHQ-12) |
| `unknown` | No statement of terms was found |

`verified: true` means the terms were read on the owner's own site.

When a config uses a `free_non_commercial`, `permission_required`,
`proprietary` or `unknown` instrument, the server logs a warning at startup and
`potato validate` lists it under NOTES. Neither stops the study: you may
already hold the permission.

## Verification

Each published scale's `verification` block says what its items were compared against:

- `primary`: the developers' own form, page or paper.
- `secondary`: a third-party copy, because the original could not be reached.
- `partial`: some items checked against the source, the rest not.
- `unverified`: no copy of the source wording could be read.

`notes` records any difference from the source, such as "circle the number" becoming "select", or a pictorial format shown as a slider. Demographic modules carry `verbatim` and `adaptation_notes` instead.

## Citations

Each instrument file includes:
- `reference`: Full citation for the original publication
- `reference_url`: DOI or URL to the publication
- `url`: Link to the instrument website or documentation

When using these instruments, please cite the original authors according to the provided references.

## Example Project

See `examples/classification/survey-demo/` for a complete example using survey instruments.

## Backward Compatibility

The existing `file:` syntax continues to work unchanged. The `instrument:` and `instruments:` keys are additions, not replacements.
