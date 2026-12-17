"""The Files page: it stays inside the folders listed on the server."""

import errno
import json
import os
import time

import pytest

import files


@pytest.fixture
def root(tmp_path):
    (tmp_path / "share" / "films").mkdir(parents=True)
    (tmp_path / "share" / "films" / "a.txt").write_text("hello")
    (tmp_path / "outside.txt").write_text("secret")
    return {"name": "Share", "path": str(tmp_path / "share"), "write": True}


def refused(work, *args, status=None):
    with pytest.raises(files.FileError) as err:
        work(*args)
    if status:
        assert err.value.status == status
    return str(err.value)


def test_lists_folders_first_and_never_climbs_out(root):
    assert [e["name"] for e in files.listing(root, "")["entries"]] == ["films"]
    assert files.listing(root, "films")["entries"][0]["size"] == 5
    for path in ("..", "../outside.txt", "films/../..", "films/\x00"):
        refused(files.listing, root, path)
    # An absolute path is read as relative to the root.
    refused(files.file_for_download, root, "/etc/passwd", status=404)


def test_a_link_out_of_the_root_is_shown_but_not_followed(root, tmp_path):
    try:
        os.symlink(str(tmp_path), os.path.join(root["path"], "way-out"), target_is_directory=True)
    except (OSError, NotImplementedError):
        pytest.skip("symlinks cannot be made here")
    entry = next(e for e in files.listing(root, "")["entries"] if e["name"] == "way-out")
    assert entry["type"] == "link" and not entry["to_folder"]
    refused(files.listing, root, "way-out", status=403)
    refused(files.file_for_download, root, "way-out/outside.txt", status=403)
    # Deleting the link moves the link, not what it points to.
    files.delete(root, "way-out")
    assert (tmp_path / "outside.txt").read_text() == "secret"


def test_a_read_only_root_changes_nothing(root):
    root["write"] = False
    for work, args in [(files.make_folder, ("", "new")), (files.rename, ("films/a.txt", "b.txt")),
                       (files.delete, ("films/a.txt",)), (files.empty, (".wyrm-trash",)),
                       (files.Upload, ("", "u.txt", 10))]:
        refused(work, root, *args, status=403)
    refused(files.paste_plan, root, ["films/a.txt"], root, "", False, status=403)
    assert files.listing(root, "films")["entries"][0]["name"] == "a.txt"


def test_nothing_is_overwritten_and_names_are_single(root):
    files.make_folder(root, "", "other")
    files.make_folder(root, "films", "a2")
    refused(files.make_folder, root, "", "other", status=409)
    refused(files.rename, root, "films/a.txt", "a2", status=409)
    for name in ("", ".", "..", "x/y", "x\\y", "x\n", "n" * 300):
        refused(files.make_folder, root, "", name)
    refused(files.paste_plan, root, ["films"], root, "films/a2", False)
    refused(files.paste_plan, root, ["films/a.txt"], root, "nowhere", False, status=404)
    refused(files.rename, root, "", "x", status=403)


def test_delete_goes_to_the_trash_and_only_from_there_for_good(root):
    where, for_good = files.delete(root, "films/a.txt")
    assert not for_good and os.path.isfile(where)
    relative = os.path.relpath(where, os.path.realpath(root["path"])).replace(os.sep, "/")
    assert relative.startswith(files.TRASH + "/")
    assert files.listing(root, files.TRASH)["in_bin"]
    assert files.delete(root, relative) == ("", True)
    assert not os.path.exists(where)


def test_upload_lands_whole_or_not_at_all(root):
    up = files.Upload(root, "films", "new.bin", 10)
    up.write(b"12345")
    up.finish()
    up.discard()
    big = files.Upload(root, "films", "big.bin", 3)
    refused(big.write, b"12345", status=413)
    big.discard()
    assert sorted(e["name"] for e in files.listing(root, "films")["entries"]) == ["a.txt", "new.bin"]
    refused(files.Upload, root, "films", "a.txt", 10, status=409)


def test_a_folder_with_a_share_mounted_inside_stays_put(root, tmp_path, monkeypatch):
    films = os.path.join(os.path.realpath(root["path"]), "films")
    table = tmp_path / "mounts"
    point = os.path.join(films, "nas share").replace("\\", "\\134").replace(" ", "\\040")
    table.write_text(f"server:/films {point} nfs rw 0 0\n")
    monkeypatch.setattr(files, "MOUNT_TABLE", str(table))
    for work, args in [(files.delete, ("films",)), (files.rename, ("films", "old")),
                       (files.paste_plan, (["films"], root, "", True))]:
        assert "mounted inside" in refused(work, root, *args, status=403)
    files.delete(root, "films/a.txt")      # its neighbours are still ordinary files


def names(root, path=""):
    return sorted(entry["name"] for entry in files.listing(root, path)["entries"])


def other_root(tmp_path):
    (tmp_path / "other").mkdir()
    return {"name": "Other", "path": str(tmp_path / "other"), "write": True}


def test_copy_keeps_the_original_and_never_overwrites(root, tmp_path):
    other = other_root(tmp_path)
    source = {**root, "write": False}                   # copying only reads
    seen = []
    files.paste_plan(source, ["films"], other, "", False)(lambda done, total: seen.append((done, total)))
    assert names(other, "films") == ["a.txt"] and names(root, "films") == ["a.txt"]
    assert seen[-1] == (5, 5)
    refused(files.paste_plan, root, ["films"], other, "", False, status=409)
    for _ in range(2):                                  # into its own folder: a new name
        files.paste_plan(root, ["films/a.txt"], root, "films", False)()
    assert names(root, "films") == ["a (copy 2).txt", "a (copy).txt", "a.txt"]
    refused(files.paste_plan, source, ["films/a.txt"], other, "", True, status=403)


def test_cut_and_paste_moves_between_folders(root, tmp_path):
    other = other_root(tmp_path)
    files.paste_plan(root, ["films/a.txt"], other, "", True)()
    assert names(other) == ["a.txt"] and names(root, "films") == []


def test_a_cut_across_disks_copies_first_and_keeps_the_original_on_failure(root, tmp_path, monkeypatch):
    other = other_root(tmp_path)
    real = files.os.rename

    def another_disk(source, destination):
        if ".wyrm-copy-" not in source:
            raise OSError(errno.EXDEV, "cross-device")
        real(source, destination)

    monkeypatch.setattr(files.os, "rename", another_disk)
    files.paste_plan(root, ["films"], other, "", True)()
    assert names(other, "films") == ["a.txt"] and names(root) == []

    def full(*args):
        raise OSError(errno.ENOSPC, "full")

    monkeypatch.setattr(files, "_copy_tree", full)
    work = files.paste_plan(other, ["films"], root, "", True)
    assert "full" in refused(work, status=507)
    assert names(other, "films") == ["a.txt"] and names(root) == []


def test_a_nas_recycle_bin_is_emptied_for_good(root):
    recycle = os.path.join(root["path"], "#recycle")
    os.makedirs(os.path.join(recycle, "Show", "Season 1"))
    with open(os.path.join(recycle, "old.mkv"), "w") as f:
        f.write("x")
    assert files.listing(root, "#recycle")["in_bin"]
    assert files.is_for_good(root, "#recycle/old.mkv") and not files.is_for_good(root, "films/a.txt")
    assert files.delete(root, "#recycle/old.mkv") == ("", True)
    assert files.empty(root, "#recycle") == 1
    assert os.path.isdir(recycle) and os.listdir(recycle) == [] and names(root) == ["#recycle", "films"]
    # Deleting the bin itself empties it and keeps the folder.
    os.mkdir(os.path.join(recycle, "again"))
    assert files.delete(root, "#recycle") == ("", True) and os.listdir(recycle) == []
    refused(files.empty, root, "films", status=403)
    refused(files.empty, root, "", status=403)


def test_a_link_cannot_pose_as_a_bin(root):
    try:
        os.symlink(os.path.join(root["path"], "films"), os.path.join(root["path"], "#recycle"),
                   target_is_directory=True)
    except (OSError, NotImplementedError):
        pytest.skip("symlinks cannot be made here")
    refused(files.empty, root, "#recycle", status=403)
    assert names(root, "films") == ["a.txt"]


def test_jobs_report_how_they_ended():
    jobs = files.Jobs()

    def fails(progress):
        raise files.FileError("no room")

    good, bad = jobs.start("good", lambda progress: progress(3, 4)), jobs.start("bad", fails)
    deadline = time.time() + 5
    while time.time() < deadline and any(jobs.get(j["id"])["state"] == "running" for j in (good, bad)):
        time.sleep(0.01)
    assert jobs.get(good["id"])["state"] == "done" and jobs.get(good["id"])["done"] == 3
    assert jobs.get(bad["id"]) == {**bad, "state": "failed", "error": "no room"}
    assert jobs.get("nope") is None


def test_the_dashboards_own_files_are_off_limits():
    own = {"name": "Own", "path": files.APP_DIR, "write": True}
    refused(files.listing, own, "backend", status=403)
    refused(files.delete, own, "backend", status=403)


def test_config_is_read_only_unless_it_says_write(tmp_path):
    path = tmp_path / "files.local.json"
    assert files.load_config(str(path))["roots"] == []
    path.write_text(json.dumps({"max_upload_mb": 1, "roots": [
        {"name": "A", "path": str(tmp_path)},
        {"name": "B", "path": str(tmp_path), "write": "yes"},
        {"name": "C", "path": "relative"}]}))
    config = files.load_config(str(path))
    assert [(r["name"], r["write"]) for r in config["roots"]] == [("A", False), ("B", False)]
    assert config["max_upload"] == 1024 * 1024 and config["error"]
    path.write_text("not json")
    assert files.load_config(str(path))["roots"] == []


def test_download_tickets_work_once_and_expire():
    tickets = files.DownloadTickets()
    ticket = tickets.issue("s", "Share", "a.txt", 1000)
    assert tickets.redeem(ticket, 1001) == ("s", "Share", "a.txt")
    assert tickets.redeem(ticket, 1001) is None
    assert tickets.redeem(tickets.issue("s", "Share", "a.txt", 1000), 1061) is None


# --- through the server ---------------------------------------------------------

@pytest.fixture
def client(tmp_path, monkeypatch, root):
    from fastapi.testclient import TestClient
    import main
    monkeypatch.setattr(main, "DB_PATH", str(tmp_path / "history.db"))
    config = tmp_path / "files.local.json"
    config.write_text(json.dumps({"max_upload_mb": 5, "roots": [root]}))
    monkeypatch.setenv("HOMELAB_FILES_CONFIG", str(config))
    main.init_db()
    c = TestClient(main.app)
    token = c.post("/api/auth/register", json={"username": "tester", "password": "secret-1234"}).json()["token"]
    c.headers["Authorization"] = f"Bearer {token}"
    return c


def test_signing_in_is_needed_and_viewers_get_nothing(client):
    from fastapi.testclient import TestClient
    import main
    anonymous = TestClient(main.app)
    assert anonymous.get("/api/files/roots").status_code == 401
    assert anonymous.put("/api/files/upload?root=Share&name=x", content=b"x").status_code == 401
    added = client.post("/api/users", json={"username": "looker", "password": "secret-1234", "role": "viewer",
                                            "current_password": "secret-1234"})
    assert added.status_code == 200, added.text
    token = anonymous.post("/api/auth/login", json={"username": "looker", "password": "secret-1234"}).json()["token"]
    anonymous.headers["Authorization"] = f"Bearer {token}"
    assert anonymous.get("/api/files/list?root=Share").status_code == 403


def test_upload_larger_than_the_body_cap_then_download(client, root):
    data = os.urandom(3 * 1024 * 1024)      # over main.MAX_BODY, under the upload limit
    assert client.put("/api/files/upload?root=Share&path=films&name=big.bin", content=data).status_code == 200
    ticket = client.post("/api/files/ticket", json={"root": "Share", "path": "films/big.bin"}).json()["ticket"]
    got = client.get(f"/api/files/download?ticket={ticket}")
    assert got.content == data and "attachment" in got.headers["content-disposition"]
    assert client.get(f"/api/files/download?ticket={ticket}").status_code == 401
    too_big = client.put("/api/files/upload?root=Share&name=huge.bin", content=os.urandom(6 * 1024 * 1024))
    assert too_big.status_code == 413
    assert not any(n.startswith(".wyrm-upload") for n in os.listdir(root["path"]))
    # Every other path keeps the cap.
    assert client.post("/api/files/folder", content=b"x" * (3 * 1024 * 1024)).status_code == 413


def test_copy_paste_and_empty_through_the_server(client, root):
    def done(response):
        assert response.status_code == 200, response.text
        job = response.json()["job"]
        deadline = time.time() + 5
        while job["state"] == "running" and time.time() < deadline:
            job = client.get(f"/api/files/jobs/{job['id']}").json()
        assert job["state"] == "done", job

    done(client.post("/api/files/paste", json={"root": "Share", "paths": ["films/a.txt"],
                                               "to_root": "Share", "into": "", "cut": False}))
    os.mkdir(os.path.join(root["path"], "#recycle"))
    done(client.post("/api/files/paste", json={"root": "Share", "paths": ["a.txt"],
                                               "to_root": "Share", "into": "#recycle", "cut": True}))
    done(client.post("/api/files/empty", json={"root": "Share", "path": "#recycle"}))
    assert os.listdir(os.path.join(root["path"], "#recycle")) == []
    moved = client.post("/api/files/delete", json={"root": "Share", "paths": ["films/a.txt"]}).json()
    assert moved == {"ok": True, "job": None}
    assert client.post("/api/files/empty", json={"root": "Share", "path": "films"}).status_code == 403
