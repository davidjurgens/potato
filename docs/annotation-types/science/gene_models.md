# Gene models

The `gene_model` scheme is for curating gene models. Each item is a locus. The annotator sees the models that predictors (BRAKER, Helixer, a previous release) put there and answers with a model of their own:

- **Use** a candidate as it stands.
- **Edit** a candidate: move exon boundaries, add, delete, split or join exons, set the coding region, flip the strand, add isoforms.
- **No gene here**, when the candidates are wrong about there being a gene at all.

Checks run while they edit: splice-site dinucleotides, the start and stop codons, stop codons inside the coding region, the reading frame and the protein. A [`genome_locus`](genome_loci.md) display on the same page follows the editor's view, so read alignments, RNA-seq junctions and the predictions as igv tracks sit above the model being edited.

## Configuration

```yaml
media_directory: media

instance_display:
  fields:
    - key: locus
      type: genome_locus
      label: "Evidence"
      display_options:
        reference:
          fasta: genome/genome.fa
        tracks:
          - name: "RNA-seq junctions"
            url: evidence/junctions.bed
          - name: "braker"
            url: predictions/braker.gff3

annotation_schemes:
  - annotation_type: gene_model
    name: gene_model
    description: "What is the gene at this locus?"
    reference:
      fasta: genome/genome.fa        # its .fai next to it
    candidate_files:
      braker: predictions/braker.gff3
      helixer: predictions/helixer.gff3
    junction_files:
      RNA-seq junctions: evidence/junctions.bed
    locus_field: locus
    sync_viewer: locus               # the genome_locus display's key
    label_requirement:
      required: true
```

An item:

```json
{"id": "locus_A", "locus": "chr1:901-2130"}
```

| Option | Default | Meaning |
|---|---|---|
| `reference` | none | The genome's FASTA in the media directory, as a path or `{fasta, index}`. It needs a `.fai` index (`samtools faidx genome.fa`). Without it the editor still works, but splice sites, codons and the protein are not checked and edges do not snap to splice sites |
| `candidate_files` | none | `{source: file}`: one GFF3 or GTF file per predictor for the whole genome, read once and cut to each item's locus |
| `candidates_field` | `gene_models` | An item field with more candidates: GFF3 or GTF text, a file in the media directory, `{source: text or file}`, or a list of `{source, gff}` |
| `junction_files` | none | `{name: file}`: RNA-seq junctions as BED (one intron per line, the score column as read support; a BED12 line with blocks, as TopHat and regtools write, has an intron in each gap between its blocks) or STAR's `SJ.out.tab`. They are drawn as arcs, and exon edges snap to them first |
| `junctions_field` | none | An item field with more junction files: a path, or `{name: path}` |
| `locus_field` | `locus` | The item field with the locus, written as igv takes it (`chr1:901-2130`) |
| `sync_viewer` | none | The key of a `genome_locus` display to keep at the editor's view |
| `allow_no_gene` | `true` | Show the "No gene here" button |
| `snap` | `true` | Snap dragged exon edges to junctions, candidate exon ends and splice-site dinucleotides |
| `height` | none | Minimum height of the editor in pixels |
| `instructions` | none | Text shown above the editor |

Each gene in a candidate file whose span overlaps the locus is one candidate, with all its transcripts. GFF3 and GTF are both read, including BRAKER's GTF (gene and transcript lines with a bare id) and predictors that write CDS and UTR features without exon lines (exons are then built from them). The view opens on the locus, widened to take in every candidate.

## Building a project from predictions

`potato gene-loci` builds the project from a genome and its predictors' GFF3 or GTF files, so nobody has to choose the loci by hand:

```bash
potato gene-loci --reference genome.fa \
    --predictions braker=braker.gff3 helixer=helixer.gff3 \
    --junctions rnaseq=SJ.out.tab --busco busco/full_table.tsv \
    --curators 2 -o curation/
potato start curation/config.yaml
```

Genes that overlap on a sequence, from any predictor and on either strand, make one locus, and each locus is one item. The items are written most-needing-a-curator first, which is the order Potato hands them out in:

- **Disagreement**: the mean, over pairs of predictors, of 1 - transcript-level F1. A predictor with no gene at the locus counts as answering "no gene".
- **AED**: the highest annotation edit distance (MAKER's `_AED`, or `AED`) of a transcript at the locus, when the files carry one.
- **BUSCO**: from a genome-mode `full_table.tsv`, which has coordinates. A conserved gene that some predictor has no gene over moves its locus up, and one that every predictor missed becomes a locus of its own with no candidates.

Each item keeps its `priority` and its `reasons`, which also show as the item's note. Item ids come from the locus's coordinates (`chr1_1001_2030`), so a rebuild that only re-ranks the loci keeps the answers given on them. A new prediction that widens or merges a locus changes its coordinates and so its id, and answers on the old id are no longer shown: rebuild into a fresh project, or before anyone annotates. The genome, predictions and junctions are copied into the project's media folder (`--link` hard-links them instead, which saves space but means a later edit to an original also changes the project), and the genome gets a `.fai` if it has none.

| Option | Default | Meaning |
|---|---|---|
| `--reference` | required | The genome FASTA |
| `--predictions` | required | `NAME=FILE` for each predictor; a name is letters, digits, `_`, `-` and `.`, and becomes the file's name in the project |
| `--junctions` | none | `NAME=FILE`: RNA-seq junctions, BED or STAR `SJ.out.tab` |
| `--busco` | none | A BUSCO v4 or v5 `full_table.tsv` from a genome-mode run |
| `--curators` | `1` | Curators per locus; 2 or more to measure their agreement |
| `--flank` | `200` | Bases either side of each locus |
| `--limit` | none | Keep only the first N loci of the queue |
| `--link` | off | Hard-link the files into the project instead of copying them |
| `--force` | off | Write into a folder that is not empty (its `annotation_output` is kept) |
| `-o`, `--output` | required | The project folder to write |

## Editing

The editor shows a ruler, the reference bases once you zoom in far enough, the junctions as arcs (thicker for more reads), one row per candidate transcript, and a **Your model** row per isoform of the answer. Thin boxes are UTRs and thick boxes the coding region; the arrows on the introns give the strand.

| Gesture | What it does |
|---|---|
| Click **Use** on a candidate | Copies the candidate's transcripts into your model |
| Click an exon | Selects it |
| Drag an exon's edge | Moves that boundary. It snaps, in this order, to a junction's end on the gene's strand, to the other models' exon ends, and, at an intron, to the splice-site dinucleotides (AG before an exon, GT after it, on the gene's strand). Hold Alt to drag without snapping |
| Drag along an empty part of the Your model row | Draws a new exon |
| Drag the ruler | Pans |

The toolbar adds, deletes, splits and joins exons, finds the coding region (the longest open reading frame of at least 30 codons in the spliced transcript, the first of equal ones), makes the transcript non-coding, flips the strand, adds an isoform (a copy of the current one) or deletes it, and undoes and redoes.

With the editor focused:

| Key | What it does |
|---|---|
| Tab, Shift+Tab | Next or previous exon; past either end, or Shift+Tab with nothing selected, focus leaves the editor |
| `[`, `]` | Work on the selected exon's start or end |
| Left, Right | Move that edge one base (Shift: 10 bases); with no exon selected, pan. While the editor has focus these keys stay in it and do not move to the next or previous item |
| Alt+Left, Alt+Right | Move that edge to the next splice-site dinucleotide, short of the neighbouring exon. A transcript's outer ends are not splice sites, so these keys leave them alone |
| Delete, Backspace | Delete the selected exon |
| `+`, `-` | Zoom |
| Ctrl+Z, Ctrl+Shift+Z | Undo, redo |
| Escape | Clear the selection |

## Checks

After each change the server checks every isoform against the reference and lists what it finds under the editor, with the length of each isoform's protein:

| Check | Level |
|---|---|
| Exons that overlap or touch | Error |
| A stop codon inside the coding region | Error |
| An intron that is not GT-AG (GC-AG and AT-AC are shown as notes, being known minor forms) | Warning |
| A coding region that does not start with ATG, or does not end with a stop codon | Warning |
| A coding region whose length is not a whole number of codons | Warning |

## The answer

The answer is one JSON value:

```json
{"decision": "edited",
 "based_on": "braker:A",
 "transcripts": [{"id": "A.t1", "seqid": "chr1", "strand": "+",
                  "exons": [[1001, 1130], [1311, 1430]],
                  "cds": [1041, 1400]}]}
```

`decision` is `accepted` (a candidate taken as it stands), `edited` or `no_gene`. `based_on` names the candidate the model started from. Coordinates are 1-based and inclusive, as in GFF. `cds` is the coding region's lowest and highest base, whatever the strand; its pieces are the exons cut to that range.

Each answer also carries `edits`, its history as the browser recorded it: a working record for the people curating, not an audit trail. It holds one entry per change, with the operation, the annotator (`by`), the time (`at`, UTC) and what changed. `by` is whoever made that change, so an answer that passes through several hands records each of them. Moves of one exon edge made within five seconds of each other (arrow-key nudges) are one entry. The newest 1,000 entries are kept.

```json
{"op": "move_edge", "transcript": "A.t1", "exon": 3, "edge": "start",
 "from": 1677, "to": 1671, "by": "ann1", "at": "2026-12-22T17:01:02.311Z"}
```

The operations are `use`, `no_gene`, `add_exon`, `delete_exon`, `split_exon`, `join_exon`, `move_edge`, `set_cds`, `clear_cds`, `flip_strand`, `add_isoform` and `delete_isoform`.

## Agreement between curators

Give each locus to two or more curators (`max_annotations_per_item: 2` or more; the agreement page scores only items that reached their cap) and the [agreement page](../../administration/admin_dashboard.md) (`/admin/iaa`) compares their models the way gffcompare compares an annotation with a reference: at the base, exon, intron, intron-chain, transcript and locus levels. Between two curators neither side is the reference, so each level is reported as F1: the mean over pairs of curators (`exon_f1`, `intron_f1` and so on) and, in the JSON report, pooled over every pair's counts (`levels.<level>.pooled_f1`). The headline is transcript-level F1. `gene_presence` is the share of pairs who agree on whether there is a gene at all. Two curators who both answer "No gene here" agree, and count toward `gene_presence`, but they drew nothing to compare: they are left out of the structure figures and counted in `n_both_no_gene`, or a study where most loci are empty would report near-perfect agreement whatever its curators drew elsewhere. A level neither curator has anything at (the introns of two single-exon genes) is left out of that level's figure the same way.

A first or last exon may end up to 100 bases from the other curator's and still match at the exon level, as gffcompare allows by default; a single-exon transcript matches another that overlaps it by 80% of the longer. We have found no tool or study that reports agreement between curators on gene structure, so there are no published figures to compare these with yet.

## Scoring the predictors

Each predictor is a model run in the [model validation report](../../ai-intelligence/model_review.md#scoring-a-model-against-annotators), named `gene_model:<scheme>:<source>`. The report scores it against every curator who answered the locus, with the curators' agreement with each other as the ceiling. Each locus weighs the same however many curators answered it. The agreement page instead counts each pair of curators once, so a locus with three curators (three pairs) counts three times there: on the same answers its figures and the report's ceiling can differ. A model is right on a locus when every transcript's intron chain matches the curator's. The per-level detail gives sensitivity (the share of the curator's exons, introns, ... the predictor found), precision and F1 at each gffcompare level, and how often the predictor and a curator agree on whether there is a gene.

A predictor named in `candidate_files` covers the whole genome, so a locus where it has no gene counts as it predicting none, as long as it has genes somewhere on that sequence. A locus on a sequence the file has no gene on at all is left unscored, and the report says so: a predictor run on some chromosomes did not predict anything on the others. So is an item with no locus range, since every gene in the file would otherwise be its prediction. A source an item names in its own field is scored only on the items that name it.

## Exporting the curated models

`gene_model_gff3` writes every curator's models as GFF3: genes, mRNAs, exons, CDS pieces with their phases, and UTRs.

```bash
python -m potato.export --config config.yaml --format gene_model_gff3 --output out/ \
    --option versions=braker:3.0.8,helixer:0.3.3
```

The gene and each mRNA carry where the model came from in column 9:

| Attribute | Holds |
|---|---|
| `curator` | Who drew it (several, with `agreed_only`) |
| `decision` | `accepted` (a predictor's model as it stood) or `edited` |
| `based_on` | The candidate it started from, `braker:A` |
| `source_predictor`, `predictor_version` | That candidate's predictor, and its version from the `versions` option |
| `edits`, `last_edited` | How many changes the curator made, and when the last was |
| `locus` | The Potato item |

A "No gene here" answer is a comment line (`# locus_A: no gene (ann2)`), so the file records that the locus was looked at. Gene IDs are `<item>.g1` (one gene per sequence and strand of the answer), and transcripts `<gene>.t1`, `.t2`.

| Option | Default | Meaning |
|---|---|---|
| `layout` | `per_user` | `per_user`: `gene_models/<curator>.gff3`; `single`: one `gene_models.gff3`, with each gene ID prefixed by its curator |
| `agreed_only` | `false` | Write only the loci where every curator drew the same structure, once, with all of them as `curator`. Only the structure is compared: curators who reached it from different candidates still agree, and loci where everyone answered "No gene here" are written as one comment |
| `versions` | none | `name:version,...` for the predictors |

An answer that is not a valid gene model is left out, and the export says how many.

### GO terms as GAF

Give the project an ontology-backed scheme for GO terms (see [ontology labels](ontology_labels.md)), and `gaf` writes them as GAF 2.2, attached to the genes the GFF3 export writes:

```yaml
  - annotation_type: multiselect
    name: go_terms
    description: "GO terms for this gene"
    labels: []
    label_source:
      ontology: go
      service: file
      file: ontologies/go-basic.obo
```

```bash
python -m potato.export --config config.yaml --format gaf --output out/ \
    --option db=MyDB --option taxon=taxon:7227 --option reference=PMID:12345 \
    --option evidence=IDA
```

| Option | Default | Meaning |
|---|---|---|
| `reference` | required | Column 6, `PMID:...` or `GO_REF:...` |
| `evidence` | required | Column 7, the GO evidence code the curators worked from (`IDA`, `IMP`, `ISS`, `IC`, ...) |
| `taxon` | required | Column 13, `taxon:<NCBI id>` |
| `with` | none | Column 8, With/From. GO expects one for `IC`, `ISS`, `ISO`, `ISA` and some others, and the export warns when it is missing |
| `db` | `Potato` | Column 1, and who assigned the terms (column 15): letters, digits, `_`, `-` and `.` |
| `layout`, `agreed_only` | as the GFF3 export | Give the same values as for `gene_model_gff3`, so the gene IDs in the two files match |
| `object_type` | `protein` | Column 12 |

The aspect (P, F or C) comes from the term's namespace in the OBO file. The relation follows from it: `involved_in`, `enables`, `located_in`, and `part_of` for a protein-containing complex (GO:0032991 and below). Column 10, the gene's name, is left empty, since a model has none. Every GO term picked on a locus goes to every gene of the curator's answer there (with several gene_model schemes, the first one's), and two curators who picked the same term for the same gene give one line. A term picked through OLS4 has no namespace here and is left out, as is a term on a locus where the curator drew no gene; the export counts both.

## Example

`examples/advanced/gene-model-curation/` has a synthetic 12 kb genome with two genes and the calls of two predictors. The BRAKER-style file has both genes right but misses an isoform. The Helixer-style file moves an exon start off its splice site and misses a stop codon in one gene, starts the coding region late in the other, and calls a gene where there is none.

```bash
python potato/flask_server.py start examples/advanced/gene-model-curation/config.yaml -p 8000
```

## Troubleshooting

- **"No reference sequence is configured"**: the scheme has no `reference`, or its FASTA or `.fai` is not in the media directory.
- **No candidates**: check that the locus field's sequence name matches the GFF's column 1, and that the locus overlaps a gene. A candidate file that cannot be read is logged in the browser console.
- **"The reference has no sequence named ..."**: the GFF and the FASTA name the sequence differently (`chr1` against `1`).

## Related

- [Genome loci](genome_loci.md): the igv.js display
- [Variant review example](genome_loci.md#configuration)
