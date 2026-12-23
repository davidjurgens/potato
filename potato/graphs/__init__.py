"""
Graphs: reading and writing the common graph file formats, for the
``graph_annotation`` scheme and its exporter.

See :mod:`potato.graphs.formats`.
"""

from potato.graphs.formats import (  # noqa: F401
    FORMATS, GraphFormatError, WRITERS, detect_format, edge_keys, read_graph, to_node_link,
)
