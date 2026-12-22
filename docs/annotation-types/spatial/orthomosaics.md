# Orthomosaics and Aerial LiDAR

A drone survey usually ends in two products: an orthomosaic (the photos
stitched into one georeferenced picture, often gigapixels) and, with a lidar
payload, a point cloud of the site. Potato annotates both, and the boxes drawn
on an orthomosaic export in map coordinates.

## Orthomosaics

Serve the orthomosaic as an `image_annotation` item and open it in the deep
zoom viewer, which fetches only the tiles on screen:

```yaml
annotation_schemes:
  - annotation_type: image_annotation
    name: objects
    description: "Box every vehicle and outline every building"
    viewer: deepzoom
    tools: [rotated_bbox, polygon]
    labels:
      - name: vehicle
      - name: building
```

```json
{"id": "site_042", "image_url": "orthos/site_042.tif"}
```

Rotated boxes suit vehicles, ships and planes seen from above; see
[image annotation](../multimedia/image_annotation.md) for the tools and the
deep zoom viewer. A flat GeoTIFF is read with Pillow, which holds one zoom
level in memory at a time, up to 640 megapixels by default. A tiled, pyramidal
GeoTIFF is read a tile at a time through openslide (the `wsi` extra). The
picture must be 8-bit RGB or greyscale; convert a 16-bit or multispectral
mosaic first, for example with
`gdal_translate -ot Byte -scale -b 1 -b 2 -b 3 in.tif ortho.tif`.

### Exporting in map coordinates

The `image_geojson` export takes every shape drawn on a GeoTIFF from the
picture's pixels to the map, using the GeoTIFF's own georeferencing tags
(ModelPixelScale and ModelTiepoint, or ModelTransformation, and the EPSG code
in its GeoKey directory), and writes RFC 7946 GeoJSON in EPSG:4326:

```bash
python -m potato.export --config config.yaml --format image_geojson --output out/
```

| Shape | GeoJSON |
|---|---|
| Box, rotated box | Polygon of its four corners, turned as drawn |
| Polygon, ellipse | Polygon |
| Polyline | LineString |
| Landmark | Point |

Each feature's properties are its `label`, `shape`, `item_id`, `user_id`,
`schema` and its attributes. `--option layout=single` writes one file instead
of one per item. Only the tags are read, so a gigapixel mosaic exports as fast
as a thumbnail. A GeoTIFF in a projected CRS (UTM, a national grid) is
reprojected with pyproj, which the `geo` extra installs; without it those
items are left out and the export says how many. A picture that is not a
GeoTIFF, or one whose EPSG code pyproj does not know, is left out the same
way, and so is a shape with a corner outside its coordinate system's area of
use.

### Training on tiles

A detector cannot take a gigapixel picture at once. The
[model training](../../ai-intelligence/model_training.md#whole-slides-and-other-large-images) tiling options cut
large pictures into overlapping tiles for training and merge the tile
predictions back onto the whole mosaic, so prelabels land where the boxes
were drawn and export to the map the same way.

## Aerial LiDAR

A survey's LAS or LAZ file opens in the
[point cloud viewer](point_cloud.md) like any scan; LAZ needs the `lidar`
extra. Georeferenced coordinates (UTM eastings in the hundreds of thousands)
are read against an origin so they keep their precision on the GPU, and the
boxes are stored in the file's own coordinates. A large cloud (tens of
millions of points) is served as an octree, so the viewer loads detail only
where the camera is looking; see
[large clouds](point_cloud.md#large-clouds-detail-where-the-camera-is-looking).

## Related

- [Drone flight metadata](../../tools/flight_metadata.md): flight paths and camera footprints on a map
- [Video annotation: rotated boxes](../multimedia/video_annotation.md#rotated-boxes) for drone video
- [CV format matrix](../../data-export/format_matrix.md): DOTA, VisDrone and UAVDT import
- [Maps (geographic annotation)](geo_annotation.md)
