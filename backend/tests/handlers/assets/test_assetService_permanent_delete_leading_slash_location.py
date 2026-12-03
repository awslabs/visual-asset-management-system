# Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0

"""A permanent delete of an asset whose stored location key starts with a slash.

Some folder assets have a stored location key that starts with ``/``, for example ``/scans/``. Their
files are stored under ``scans/...``, the keys uploads write and the file routes use (#2240).

A permanent delete lists the asset's objects with the stored location as the S3 ``Prefix``. S3 does no
normalising: ``/scans/`` matches only keys that themselves start with ``/``, so no key passes and no
object or object version is deleted, while the asset's records are removed. The files stay in the bucket
with no asset that can reach them (#2254). The asset's preview location is handled the same way.

The stand-in for the S3 listing returns only the keys that start with the prefix it is given, as S3
does, so a listing that is handed the stored key with its slash finds nothing.
"""

import pytest

from backend.tests.handlers.assets.test_assetService_selective_unarchive import _load as _load_asset_service


STORED_LOCATION = "/scans/"
LISTED_LOCATION = "scans/"
STORAGE_BUCKET = "asset-bucket"
AUX_BUCKET = "test-aux-bucket"


class _Listing:
    """What the asset's S3 listing was asked for, and what an S3 listing returns for it.

    ``assetService`` lists with ``delete_s3_prefix_all_versions(bucket, prefix, ...)``. S3 returns the keys
    that start with ``Prefix`` exactly, so this does the same over ``keys``. Each listing is its own, as
    a listing on S3 is: it returns the keys under the prefix it was given, not the keys of an earlier one.

    ``calls`` holds ``(prefix, keys returned)`` for every listing, in order.
    """

    def __init__(self, keys):
        self.keys = list(keys)
        self.calls = []

    @property
    def prefixes(self):
        return [prefix for prefix, _ in self.calls]

    @property
    def deleted(self):
        """Every key a listing returned, in listing order: the keys the delete then removed."""
        return [key for _, found in self.calls for key in found]

    def returned_for(self, prefix):
        """The keys the one listing with ``prefix`` returned."""
        return [found for asked, found in self.calls if asked == prefix][0]

    def __call__(self, bucket, prefix, **_):
        found = [key for key in self.keys if key.startswith(prefix)]
        self.calls.append((prefix, found))
        return found


def _folder_asset(stored=STORED_LOCATION):
    """A folder asset whose stored location is ``stored``, with a preview folder of its own.

    The preview key is spelled the way the asset location is (a leading ``/`` when ``stored`` has one), as
    the issue describes: the preview location is handled the same way. The preview folder is not inside the
    asset's location, so the two listings are independent.
    """
    lead = "/" if stored.startswith("/") else ""
    return {
        "assetId": "asset-1",
        "databaseId": "db-1",
        "assetLocation": {"Key": stored},
        "previewLocation": {"Key": f"{lead}previews/{stored.lstrip('/')}"},
    }


def _files_of(stored=STORED_LOCATION):
    """The keys the asset's uploads write: the stored location without its leading ``/``."""
    listed = stored.lstrip("/")
    return [listed, f"{listed}x.txt", f"{listed}sub/y.txt"]


def _previews_of(stored=STORED_LOCATION):
    """The keys the asset's previews are written under: the preview location without its leading ``/``."""
    return [f"previews/{stored.lstrip('/')}", f"previews/{stored.lstrip('/')}x.txt.png"]


def _everything_of(stored=STORED_LOCATION):
    return _files_of(stored) + _previews_of(stored)


def _expected_prefixes(stored=STORED_LOCATION):
    """The two listing prefixes: each stored key without its leading ``/``."""
    return [stored.lstrip("/"), f"previews/{stored.lstrip('/')}"]


@pytest.fixture
def service(monkeypatch):
    """The real assetService, its S3 listing replaced by one that lists the way S3 does."""
    m = _load_asset_service()
    listing = _Listing(_everything_of())
    monkeypatch.setattr(m, "delete_s3_prefix_all_versions", listing)
    monkeypatch.setattr(m, "delete_moved_source_versions", lambda s3, bucket, asset: [])
    monkeypatch.setattr(m, "nested_locations_for", lambda asset, bucket: None)
    monkeypatch.setattr(m, "delete_assetAuxiliary_files", lambda *a, **k: None)
    monkeypatch.setattr(m, "delete_files_metadata", lambda *a, **k: None)
    monkeypatch.setattr(m, "delete_file_version_records", lambda *a, **k: None)
    monkeypatch.setattr(m, "delete_auxiliary_files_of_keys", lambda *a, **k: None)
    return m, listing


def _delete_objects(service, asset):
    m, _ = service
    deleted_items = {"s3_objects": []}
    m._delete_asset_objects_for_permanent_deletion(asset, STORAGE_BUCKET, "db-1", "asset-1", deleted_items)
    return deleted_items


@pytest.mark.unit
class TestAPermanentDeleteListsTheStoredLocation:
    def test_the_files_the_uploads_wrote_are_deleted(self, service):
        """The asset location is listed without its leading ``/``, so the listing finds the uploads."""
        _, listing = service

        deleted_items = _delete_objects(service, _folder_asset())

        # Each listing finds its own keys once its stored key is handed over without the leading '/'
        assert listing.returned_for(LISTED_LOCATION) == _files_of()
        assert listing.returned_for(_expected_prefixes()[1]) == _previews_of()
        # The delete reports every key it removed: the asset's own files, then the preview keys
        assert deleted_items["s3_objects"] == _files_of() + _previews_of()

    def test_the_previews_are_deleted_too(self, service):
        """The preview location is handled the same way: listed without its leading ``/`` as well."""
        _, listing = service

        _delete_objects(service, _folder_asset())

        assert listing.returned_for(_expected_prefixes()[1]) == _previews_of()

    def test_each_listing_is_asked_for_its_key_without_the_leading_slash(self, service):
        _, listing = service

        _delete_objects(service, _folder_asset())

        assert listing.prefixes == _expected_prefixes()

    def test_control_a_location_without_a_leading_slash_is_unchanged(self, service):
        """An asset whose stored keys have no leading ``/`` is listed as before, and the same is deleted."""
        m, listing = service
        listing.keys = _everything_of(LISTED_LOCATION)
        asset = _folder_asset(stored=LISTED_LOCATION)
        assert asset["assetLocation"]["Key"] == asset["assetLocation"]["Key"].lstrip("/")
        assert asset["previewLocation"]["Key"] == asset["previewLocation"]["Key"].lstrip("/")

        deleted_items = _delete_objects(service, asset)

        assert listing.prefixes == _expected_prefixes(LISTED_LOCATION)
        assert listing.returned_for(LISTED_LOCATION) == _files_of(LISTED_LOCATION)
        assert listing.returned_for(_expected_prefixes(LISTED_LOCATION)[1]) == _previews_of(LISTED_LOCATION)
        # The delete reports every key it removed, the preview keys after the asset's own
        assert deleted_items["s3_objects"] == _files_of(LISTED_LOCATION) + _previews_of(LISTED_LOCATION)

    def test_every_file_reported_deleted_is_a_key_the_uploads_wrote(self, service):
        """The records of the files are removed by the keys reported deleted, so they must be real keys."""
        _, listing = service

        deleted_items = _delete_objects(service, _folder_asset())

        assert deleted_items["s3_objects"] == _files_of() + _previews_of()
        assert set(deleted_items["s3_objects"]) <= set(_everything_of())
