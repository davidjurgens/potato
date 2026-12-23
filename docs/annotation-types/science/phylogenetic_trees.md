# Phylogenetic trees

`phylo_tree` draws the Newick tree stored in an item and lets the annotator
label its branches. The common use is choosing the foreground branches for a
branch-site test of selection (HyPhy's aBSREL, BUSTED or RELAX, or PAML's
branch-site model). Others are flagging clades to drop before an analysis and
marking branches whose placement looks doubtful.

The tree is drawn with [phylotree.js](https://github.com/veg/phylotree.js)
2.7.0 (MIT licence), with underscore 1.13.9 (MIT licence). Both ship with
Potato under `potato/static/vendor/` and load only on pages that have this
scheme. Below the drawing, a list shows every tip and clade with a menu of
labels. The list sets the same labels as clicks on the drawing do, and it is
how a keyboard or screen-reader user annotates.

## Item format

Each item holds a Newick string:

```json
{
  "id": "primates",
  "question": "Mark the branch leading to the great apes as Foreground.",
  "tree": "((((Human:0.0067,Chimpanzee:0.0072):0.0024,Gorilla:0.0089):0.0096,Orangutan:0.0183):0.004,(Macaque:0.0075,Baboon:0.0081):0.0262,Marmoset:0.0601);"
}
```

Internal nodes may be named, as in `(Mouse,Rat)Murinae` or with support
values such as `(A,B)95`. Branch lengths are optional. Names can be quoted,
as in `'Homo sapiens'`.

Comments in square brackets, such as NHX `[&&NHX:S=human]`, are removed
before the tree is read. A tree that already carries labels in braces, as a
HyPhy input file does (`Human{Foreground}`), shows those labels on the first
visit, and they are saved as the starting answer when they match
`branch_labels`. A starting answer counts as an answer, so a required item
can be passed without changing it.

The page cannot draw a tree with fewer than two tips, or one it cannot
read. It says which of the two applies and records it in the answer, so an
item with a broken tree does not stop an annotator at a required question.

When the server starts, it logs a warning for each of these:
- an item whose tree cannot be read or has fewer than two tips;
- a tree with comments, which are removed;
- a tree with repeated tip names;
- a tree with more than 500 tips;
- no item having a string in `tree_field`.

## Configuration

```yaml
annotation_schemes:
  - annotation_type: phylo_tree
    name: branches
    description: "Label the branches for the selection test."
    tree_field: tree
    branch_labels:
      - {name: Foreground, color: "#e15759"}
      - {name: Background, color: "#4e79a7"}
      - Uncertain
    tree_layout: linear
    show_branch_lengths: true
```

| Key | Default | Meaning |
|---|---|---|
| `branch_labels` | required | Labels for branches: names, or `{name, color}` entries |
| `tree_field` | `tree` | The item field that holds the Newick string |
| `tree_layout` | `linear` | `linear` (rectangular, root on the left) or `radial`. On a drawing narrower than 480 pixels, such as a phone, the tree is drawn linear |
| `show_branch_lengths` | `true` | Draws branches to scale, with a scale bar. With `false`, every branch has the same length (a cladogram) |
| `align_tips` | `false` | Lines the tip names up on the right |
| `height` | grows with the tree | Height of the drawing in pixels, 150 to 3000. Unset, a linear tree gets about 18 pixels per tip, at least 460, and the drawing scrolls; a radial tree is as tall as it is wide |
| `instructions` | none | A line of text above the labels |

Labels are written into the tagged Newick as `{label}`, so a label cannot
contain spaces or any of `{ } [ ] ( ) : ; , ' "`. Labels without a colour
get one from a ten-colour palette, in order.

## Annotating

- **Pick a label** from the row of buttons above the drawing. The first
  label is picked when the page opens.
- **Label a branch:** click its line, the tip name at its end, or, for a
  branch into a clade, the dot where the clade splits. The branch turns the
  label's colour.
- **Remove a label:** click the branch again while its label is picked.
  Clicking it with another label picked changes the label.
- **Label from the list:** open **Label from a list** below the drawing.
  Tips come first, then clades, each with a menu of labels. A clade is listed
  by its name, if it has one, and its tips; long tip lists are shortened to
  the first three and a count. Type in the filter box to show only the rows
  that contain the text.

The line under the drawing says which label is picked and what the last
click did. Screen readers announce it.

## Stored answer

```json
{
  "branches": {"Gorilla": "Foreground", "{Baboon,Macaque}": "Background"},
  "tagged_newick": "((((Human:0.0067,Chimpanzee:0.0072):0.0024,Gorilla{Foreground}:0.0089):0.0096,Orangutan:0.0183):0.004,(Macaque:0.0075,Baboon:0.0081){Background}:0.0262,Marmoset:0.0601):0;"
}
```

`branches` maps each labelled branch to its label:
- A tip's branch is keyed by the tip's name. When several tips share a name,
  they are keyed `A#1`, `A#2`, and so on, in the order they appear in the
  Newick string.
- A clade's branch is keyed by the keys of its tips, sorted, in braces. Keys
  therefore do not depend on the order the tree was written in.
- Internal node names are not used as keys, because they are often support
  values.
- Unlabelled branches are absent.

`tagged_newick` is the tree with `{label}` after each labelled node's name.
That is the form HyPhy's `--branches` option reads. It is written from the
same labels as `branches`, so the two always agree:
- Branch lengths are kept as the input wrote them, negative ones included.
- The root keeps the name the input gave it, if any, and gets no length it
  did not have.
- Names with spaces or punctuation are quoted.
- Comments in square brackets are not kept.

The root has no branch, so it cannot be labelled.

An item counts as annotated when at least one branch has a label. A tree the
page could not draw is stored as
`{"branches": {}, "tagged_newick": "", "unreadable": "too_small"}`, or with
`"unreadable"` or `"no_tree"` as the reason, and also counts, so it does not
block a required item. The empty `branches` and the reason show in the export.
If the item's data is fixed later, the next visit replaces the reason with an
empty answer, so the item needs labelling again.

## Example

```bash
python potato/flask_server.py start examples/advanced/phylo-tree-selection/config.yaml -p 8000
```

The example has three small trees made up for the purpose. One has internal
node names and one has no branch lengths.

## Troubleshooting

- **"This item has no tree to show."** The field is missing or empty.
- **"This item's tree could not be read."** The string is not Newick: an
  unbalanced parenthesis, an unclosed quote, or text after the `;`. The
  server's start-up log names the item and the reason.
- **A label from an earlier export is missing after the data changed.** The
  key is a node name or a tip set. Renaming a node, or adding or removing a
  tip under a clade, changes the key.
- **The config is refused with "cannot contain spaces".** Use `Foreground`
  or `foreground_1`, not `Fore ground`.

## Related documentation

- [Gene models](gene_models.md): curate gene structures on a genome track
- [Graph annotation](../structured/graph_annotation.md): label nodes and
  edges of a general graph
- [Schemas and templates](../schemas_and_templates.md): all annotation types
