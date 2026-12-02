# Click-to-Reveal Images

The `click_reveal` scheme shows the item's image blurred. Each click shows a
sharp circle of the image around the point clicked, and the click is
recorded with its position and time, up to a limit. The clicks record where
an annotator looked for the information they needed. CapMIT1003 used this
click-contingent method to collect attention alongside captions. Pair the
scheme with a `text` scheme for the caption, or with any other question about
the image.

## Configuration

```yaml
annotation_schemes:
  - annotation_type: click_reveal
    name: attention
    description: "Click the places you want to see clearly (up to 10)"
    source_field: image_url
    blur: 24
    radius: 0.05
    max_clicks: 10
    min_clicks: 1
    label_requirement:
      required: true

  - annotation_type: text
    name: caption
    description: "Describe the image in one sentence"
```

| Option | Default | Description |
|---|---|---|
| `source_field` | `image` | Item field holding the image URL: an `http`/`https` URL, a path such as `/media/scene.png`, a `data:image/` URL, or a file name under `media_directory` |
| `blur` | `24` | Blur of the hidden image, in CSS pixels at its displayed size (0 to 200) |
| `radius` | `0.05` | Radius of each revealed circle, as a fraction of the image width (0.005 to 0.5) |
| `max_clicks` | `10` | Clicks allowed per item. Clicks past the limit do nothing |
| `min_clicks` | `0` | Clicks needed before the scheme counts as answered. A required scheme blocks Next until then |

### Setting the radius from visual angle

CapMIT1003 reveals a window of 2 degrees of visual angle. The radius that
matches depends on how large the image appears and how far the viewer sits.
For an image shown `W` cm wide viewed from `D` cm, a window of `a` degrees
across has radius

    radius = D * tan(a / 2) / W

For example, a 2-degree window on an image 30 cm wide at 60 cm has radius
`60 * tan(1°) / 30 ≈ 0.035`. A crowdsourcing platform does not control the
viewing distance. Report the radius there as a fraction of the image.

## Annotating

Click anywhere on the blurred image. Each click shows that circle clearly and
keeps it shown; the line under the image says how many clicks are left. A
click cannot be taken back, because the annotator has seen that part of the
image. Revealed circles come back when the annotator returns to the item.

## What is stored

```json
{"attention": {"clicks": "{\"clicks\": [{\"x\": 0.4125, \"y\": 0.3267, \"t\": 1840}, {\"x\": 0.6, \"y\": 0.52, \"t\": 3105}], \"width\": 800, \"height\": 533}"}}
```

`x` and `y` are fractions of the image (0 is the left or top edge), `t` is the
time in milliseconds since the image was shown on that page load, and
`width` and `height` are the image's natural size in pixels, so
`x * width` gives image pixels. When the annotator comes back to an item and
adds clicks, `t` for the new clicks counts from the new page load.

The server refuses a saved answer with more clicks than `max_clicks`, fewer
than `min_clicks`, or a click whose `x` or `y` is outside 0 to 1 or whose `t`
is negative.

## Related

- [Image Annotation](image_annotation.md): boxes, polygons and points on an image
- [Per-Object Attributes](object_attributes.md)
