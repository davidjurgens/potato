# Sequence alignments

`sequence_alignment` shows a multiple sequence alignment and lets the
annotator mark rectangular regions on it (a range of sequences by a range of
alignment columns) with labels. Uses include marking conserved motifs,
flagging blocks an aligner got wrong, and recording domain boundaries.

The alignment is drawn by `<nightingale-msa>` from EMBL-EBI's
[Nightingale](https://github.com/ebi-webcomponents/nightingale) components,
version 5.12.0 (MIT licence). Potato ships esm.sh's bundle of it under
`potato/static/vendor/nightingale-msa-5.12.0/`, with the licences of the code
the bundle includes (Lit, d3 and lodash-es), and loads it only on pages that
have this scheme. Below the alignment, menus and number boxes add regions,
and a list relabels or deletes them, so the scheme works from the keyboard.

## Item format

Each item holds an alignment in one field, in one of three forms:

- FASTA text: each record's name is the first word of its `>` line, and
  wrapped sequence lines are joined.
- Stockholm text: interleaved blocks are joined per name, and `#=` markup
  lines are skipped.
- A list of `{"name": ..., "sequence": ...}` entries.

```json
{
  "id": "family-1",
  "question": "Mark the conserved motif and any misaligned block.",
  "alignment": ">human\nMKTAYIAKQRQISFVKSHFSRQ\n>mouse\nMKTAYIAKQRQ-SFVKSHFSRQ\n>fly\nMRTAYLAKQRE-SYVKAHFARQ\n"
}
```

Gaps are `-`. When the server starts, it logs a warning for each of these:
- an item whose alignment cannot be read;
- an alignment whose sequences differ in length;
- repeated sequence names;
- an alignment of more than 2,000 sequences or 20,000 columns;
- no item having an alignment in `alignment_field`.

## Configuration

```yaml
annotation_schemes:
  - annotation_type: sequence_alignment
    name: regions
    description: "Mark conserved motifs and misaligned blocks."
    alignment_field: alignment
    region_labels:
      - {name: motif, color: "#59a14f"}
      - {name: misaligned, color: "#e15759"}
      - unsure
    color_scheme: clustal2
```

| Key | Default | Meaning |
|---|---|---|
| `region_labels` | required | Labels for regions: names, or `{name, color}` entries with a hex colour |
| `alignment_field` | `alignment` | The item field that holds the alignment |
| `color_scheme` | `clustal2` | How residues are coloured: one of Nightingale's schemes, such as `clustal`, `zappo`, `taylor`, `hydro`, `nucleotide` (for DNA and RNA) or `conservation` |
| `tile_height` | `20` | Height of a row in pixels, 10 to 60 |
| `label_width` | `140` | Width of the sequence-name column in pixels, 0 to 600; 0 hides the names. On a narrow page the column takes at most a quarter of the width |
| `instructions` | none | A line of text above the alignment |

## Annotating

- **Pick a label** from the row of buttons. The first label is picked when
  the page opens.
- **Mark a region:** click the residue at one corner, then the residue at
  the opposite corner. The region is drawn as you move between the two
  clicks. **Escape** cancels a started region.
- **Move along a long alignment:** the alignment is shown a window of
  columns at a time, each column at least 16 pixels wide (on a page too
  narrow for that, at least 10 columns are shown). **Previous
  columns** and **Next columns** move the window, and the line between them
  says which columns are shown. Focusing a region in the list moves the
  window to it.
- **Add a region from the keyboard:** choose the first and last sequence,
  type the first and last column, choose a label, and press **Add region**.
- **Change or delete** a region in the list.

## Stored answer

```json
{
  "regions": [
    {"id": "reg-1", "rows": [3, 4], "sequences": ["var_c", "var_d"],
     "columns": [40, 44], "label": "misaligned"}
  ],
  "next_id": 2
}
```

- `rows` are 0-based positions in the alignment. `sequences` holds the names
  of the first and last of them; when names repeat, `rows` tells them apart.
- `columns` are 1-based alignment columns. Both ends are included.
- Region numbers are not reused for the item after a region is deleted.

An item counts as annotated when it has at least one labelled region. An
item whose alignment cannot be read is stored with
`"unreadable": "no_alignment"` and also counts, so it does not block a
required question. Once the alignment is fixed, the next visit drops the
reason.

## Example

```bash
python potato/flask_server.py start examples/advanced/sequence-alignment/config.yaml -p 8000
```

The example has two made-up alignments of six and four sequences, one in
FASTA and one in Stockholm, with a gap block to find.

## Troubleshooting

- **"This item has no alignment that can be read."** The text does not
  start with `>` or `# STOCKHOLM`, or a Stockholm line is not
  `name sequence`. The server's start-up log names the item.
- **Residues are too small or the window too narrow.** The window size
  follows the width of the page; widen the window or lower `label_width`.

## Related documentation

- [Phylogenetic trees](phylogenetic_trees.md): label the branches of the
  tree inferred from an alignment
- [Genome loci](genome_loci.md): annotate positions on a reference genome
- [Schemas and templates](../schemas_and_templates.md): all annotation types
