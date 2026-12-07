"""A media file an item names is served only to people who have that item.

Any signed-in account could fetch any file in the media directory, and on a
study with open registration anyone can sign in; file names are easy to
walk. See potato/server_utils/media_item_access.py.
"""

import os

import pytest
import requests

from tests.helpers.flask_test_setup import FlaskTestServer
from tests.helpers.port_manager import find_free_port
from tests.helpers.test_utils import (cleanup_test_directory, create_test_config,
                                      create_test_data_file, create_test_directory)

ADMIN_KEY = "media-per-item-admin-key"
SCHEMES = [{"name": "rating", "annotation_type": "radio", "labels": ["good", "bad"],
            "description": "Rating"}]
PNG = (b"\x89PNG\r\n\x1a\n\x00\x00\x00\rIHDR\x00\x00\x00\x01\x00\x00\x00\x01\x08\x06"
       b"\x00\x00\x00\x1f\x15\xc4\x89\x00\x00\x00\rIDATx\x9cc\xf8\xff\xff?\x00\x05\xfe"
       b"\x02\xfe\xa7\x35\x81\x84\x00\x00\x00\x00IEND\xaeB`\x82")


def _participant(base, user):
    s = requests.Session()
    s.post(f"{base}/register", data={"email": user, "pass": "pw"}, timeout=10)
    s.post(f"{base}/auth", data={"email": user, "pass": "pw"}, timeout=10)
    s.get(f"{base}/annotate", timeout=10)
    iid = s.get(f"{base}/api/current_instance", timeout=10).json()["instance_id"]
    return s, iid


class TestMediaPerItem:
    @pytest.fixture(scope="class", autouse=True)
    def server(self, request):
        d = create_test_directory("media_per_item")
        os.makedirs(os.path.join(d, "media", "imgs"), exist_ok=True)
        for sub in ("dirA", "dirB"):
            os.makedirs(os.path.join(d, "media", sub), exist_ok=True)
        for name in ("imgs/a1.png", "imgs/a2.png", "imgs/a3.png", "imgs/shared_logo.png",
                     "imgs/unlisted.png", "imgs/my scan.png", "imgs/scan (1).png",
                     "dirA/same.png", "dirB/same.png", "imgs/caf\u00e9.png",
                     "imgs/long.png", "imgs/md.png", "imgs/css.png", "imgs/srcA.png",
                     "imgs/srcB.png", "imgs/rel.png", "imgs/semi.png", "imgs/pipe.png",
                     "imgs/ent.png", "imgs/back.png"):
            with open(os.path.join(d, "media", name), "wb") as f:
                f.write(PNG)
        # Item 1 also names dirA/same.png; items 2 and 3 name dirB/same.png and
        # files whose names stop a naive tokenizer (space, brackets, %20).
        extra = {1: ' <img src="/media/dirA/same.png">',
                 2: ' <img src="/media/imgs/my%20scan.png"> <img src="/media/dirB/same.png">',
                 3: ' see imgs/scan (1).png <img src="/media/imgs/caf\u00e9.png">'
                    ' ![chart](/media/imgs/md.png)'
                    ' <div style="background:url(/media/imgs/css.png)"></div>'
                    ' <img srcset="/media/imgs/srcA.png 1x, /media/imgs/srcB.png 2x">'
                    + "x" * 25000 + ' <img src="/media/imgs/long.png">'
                    ' <img src=media/imgs/rel.png> a;/media/imgs/semi.png;b'
                    ' x|/media/imgs/pipe.png|y <img src="/media/imgs/ent&#46;png">'
                    ' path: imgs\\back.png'}
        data = create_test_data_file(d, [
            {"id": f"item{i}", "text": f'<img src="/media/imgs/a{i}.png"> item {i}'
                                     + (' <img src="/media/imgs/shared_logo.png">'
                                        if i > 1 else "") + extra[i],
             "scan": "imgs/scan (1).png" if i == 3 else ""}
            for i in (1, 2, 3)])
        cfg = create_test_config(
            d, SCHEMES, data_files=[data], admin_api_key=ADMIN_KEY,
            assignment_strategy="fixed_order", max_annotations_per_user=1,
            max_annotations_per_item=1,
            additional_config={"annotation_task_instructions":
                               '<img src="/media/imgs/shared_logo.png">'})
        srv = FlaskTestServer(port=find_free_port(preferred_port=9911), config_file=cfg)
        if not srv.start():
            pytest.fail("server did not start")
        request.cls.base = srv.base_url
        request.cls.test_dir = d
        from potato.server_utils import media_item_access
        media_item_access.reset()
        yield
        srv.stop()
        cleanup_test_directory(d)

    def _media(self, s, name, **kw):
        return s.get(f"{self.base}/media/imgs/{name}", timeout=10, **kw)

    def test_each_participant_gets_their_own_items_files_only(self):
        s1, own1 = _participant(self.base, "media_p1")
        s2, own2 = _participant(self.base, "media_p2")
        assert own1 != own2
        n1, n2 = own1.replace("item", "a") + ".png", own2.replace("item", "a") + ".png"
        assert self._media(s1, n1).status_code == 200
        assert self._media(s2, n2).status_code == 200
        r = self._media(s1, n2)
        assert r.status_code == 403
        assert PNG not in r.content
        assert self._media(s2, n1).status_code == 403
        # An item nobody has yet is closed to both.
        assert self._media(s1, "a3.png").status_code == 403

    def _holder_of_item1(self, prefix):
        from potato.user_state_management import get_user_state_manager
        for n in range(4):
            cand = requests.Session()
            user = f"{prefix}_{n}"
            cand.post(f"{self.base}/register", data={"email": user, "pass": "pw"}, timeout=10)
            cand.post(f"{self.base}/auth", data={"email": user, "pass": "pw"}, timeout=10)
            if get_user_state_manager().get_user_state(user).get_assigned_instance_ids() \
                    == {"item1"}:
                return cand
        pytest.fail("no participant was given item1")

    def _raw(self, s, path):
        """GET without client-side path normalisation (no dot-segment removal)."""
        import http.client
        from urllib.parse import urlsplit
        u = urlsplit(self.base)
        conn = http.client.HTTPConnection(u.hostname, u.port, timeout=10)
        cookie = "; ".join(f"{k}={v}" for k, v in s.cookies.items())
        conn.request("GET", path, headers={"Cookie": cookie})
        r = conn.getresponse()
        body = r.read()
        conn.close()
        return r.status, body

    def test_dot_segments_and_sub_routes_do_not_bypass_it(self):
        s = self._holder_of_item1("media_dots")
        assert self._media(s, "a2.png").status_code == 403
        for path in ("/media/imgs/a2.png/.", "/media/imgs/a2.png/x/..",
                     "/media/imgs/./a2.png", "/media/dirA/../imgs/a2.png",
                     "/media/IMGS/A2.PNG", "/media/info/imgs/a2.png/.",
                     "/media/proxy/imgs/a2.png/."):
            status, body = self._raw(s, path)
            assert status != 200 or PNG not in body, path

    def test_names_with_spaces_and_brackets_are_matched(self):
        s = self._holder_of_item1("media_spaces")
        assert self._media(s, "my scan.png").status_code == 403
        assert self._media(s, "scan (1).png").status_code == 403

    def test_references_in_markdown_css_srcset_and_long_text_are_matched(self):
        # Item 3 names each of these; the holder of item 1 gets none of them.
        s = self._holder_of_item1("media_refs")
        for name in ("md.png", "css.png", "srcA.png", "srcB.png", "long.png",
                     "caf\u00e9.png", "rel.png", "semi.png", "pipe.png", "ent.png",
                     "back.png"):     # back.png: only the file-name fallback sees it
            assert self._media(s, name).status_code == 403, name
        # The same file spelled in NFD (macOS opens it) is the same file.
        status, body = self._raw(s, "/media/imgs/cafe%CC%81.png")
        assert status != 200 or PNG not in body

    def test_a_shared_base_name_in_another_folder_is_not_shared(self):
        s = self._holder_of_item1("media_samename")
        assert s.get(f"{self.base}/media/dirA/same.png", timeout=10).status_code == 200
        assert s.get(f"{self.base}/media/dirB/same.png", timeout=10).status_code == 403

    def test_files_no_item_names_keep_the_login_rule(self):
        # Items 2 and 3 show the logo; so does the config. Someone holding
        # only item 1 still gets it, because the config shows it to everyone.
        s = self._holder_of_item1("media_item1")
        assert self._media(s, "unlisted.png").status_code == 200
        assert self._media(s, "shared_logo.png").status_code == 200
        assert self._media(requests.Session(), "unlisted.png").status_code == 401

    def test_an_item_added_later_is_indexed_too(self):
        # Live ingestion adds items after the index is built.
        s = self._holder_of_item1("media_late")
        assert self._media(s, "unlisted.png").status_code == 200   # builds the index
        import shutil
        media = os.path.join(self.test_dir, "media", "imgs")
        shutil.copy(os.path.join(media, "unlisted.png"), os.path.join(media, "late.png"))
        from potato.item_state_management import get_item_state_manager
        get_item_state_manager().add_item(
            "item_late", {"id": "item_late", "text": '<img src="/media/imgs/late.png">'})
        assert self._media(s, "late.png").status_code == 403

    def test_the_admin_sees_every_items_files(self):
        r = requests.get(f"{self.base}/media/imgs/a3.png",
                         headers={"X-API-Key": ADMIN_KEY}, timeout=10)
        assert r.status_code == 200 and r.content == PNG


class TestTheRuleCanBeTurnedOff:
    def test_media_access_signed_in_keeps_only_the_login_rule(self, monkeypatch):
        from types import SimpleNamespace

        from flask import Flask

        from potato.server_utils import media_item_access as mia
        app = Flask(__name__)
        app.secret_key = "t"
        monkeypatch.setattr(mia, "_roots", lambda cfg: ("/m", "/s"))
        monkeypatch.setattr(mia, "_requested_path", lambda cfg, ep, fp: "/m/imgs/a2.png")
        monkeypatch.setattr(mia, "_current_index", lambda cfg: dict(
            mia._EMPTY, items={"/m/imgs/a2.png": {"item2"}}))
        monkeypatch.setattr(mia, "may_read_one_of", lambda u, ids: False)
        monkeypatch.setattr(mia, "_elevated", lambda r, s: False)
        import potato.server_utils.config_module as cm
        for value, expected in (("signed_in", None), (None, 403)):
            monkeypatch.setattr(cm, "config", {"media_access": value} if value else {})
            with app.test_request_context("/media/imgs/a2.png"):
                from flask import request, session
                request.url_rule = SimpleNamespace(endpoint="serve_media")
                request.view_args = {"filepath": "imgs/a2.png"}
                session["username"] = "someone"
                out = mia.media_item_gate()
                assert (out.status_code if out is not None else None) == expected


class TestTheIndexIsRebuiltInTheBackground:
    def test_an_item_edited_in_place_is_picked_up(self, monkeypatch, tmp_path):
        import time

        from potato.server_utils import media_item_access as mia
        media = tmp_path / "media"
        media.mkdir()
        (media / "old.png").write_bytes(PNG)
        (media / "new.png").write_bytes(PNG)
        data = {"text": '<img src="/media/old.png">'}

        class Item:
            def get_data(self):
                return data

        class ISM:
            def get_instance_ids(self):
                return ["i1"]

            def get_item(self, iid):
                return Item()

        ism = ISM()
        monkeypatch.setattr("potato.item_state_management.get_item_state_manager",
                            lambda: ism)
        roots = (os.path.realpath(media), os.path.realpath(tmp_path / "shots"))
        monkeypatch.setattr(mia, "_roots", lambda cfg: roots)
        mia.reset()
        cfg = {}
        new_key = mia._key(os.path.join(roots[0], "new.png"))
        assert new_key not in mia._current_index(cfg)["items"]
        data["text"] = '<img src="/media/new.png">'          # edited in place
        assert new_key not in mia._current_index(cfg)["items"]  # not yet rebuilt
        monkeypatch.setattr(mia, "_FULL_REBUILD_AFTER", 0)
        mia._current_index(cfg)                                # starts the thread
        for _ in range(100):
            if new_key in mia._index["items"]:
                break
            time.sleep(0.02)
        assert mia._index["items"].get(new_key) == {"i1"}
        mia.reset()
