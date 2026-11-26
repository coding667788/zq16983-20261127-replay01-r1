"""branchpublish -- offline verification of multi-writer policy commit protocols.

A *policy version* is built from a pre-registered version id, a parent version
id, an authorisation claim and a set of immutable blocks.  Publishing requires
that at least two distinct failure domains each hold a complete, verifiable
manifest and the data of the published version.

The package provides:

* :mod:`branchpublish.model`   -- strict parsing of the immutable input spec;
* :mod:`branchpublish.sim`     -- crash-point explorer over a durable image;
* :mod:`branchpublish.checker` -- invariant evaluation and violation evidence;
* :mod:`branchpublish.opt`     -- minimum-cost commit-boundary selection;
* :mod:`branchpublish.cli`     -- the JSON command line interface.

Everything is standard library only and deterministic.
"""

__version__ = "1.0.0"
