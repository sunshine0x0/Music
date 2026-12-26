"""Adds new albums in your Music repo folder to AllArtists.json.

Put this file next to AllArtists.json, add folders like  Artist/Album/Song.wav
(plus cover.jpg), then run:  python add_music.py
"""
import io, json, re, shutil, struct, sys, time, urllib.parse, urllib.request
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

ROOT = Path(__file__).resolve().parent
JSON_PATH = ROOT / "AllArtists.json"
BASE_URL = "https://raw.githubusercontent.com/sunshine0x0/Music/main/"
AUDIO = {".wav", ".flac"}


def url_for(path):
    return BASE_URL + urllib.parse.quote(path.relative_to(ROOT).as_posix(), safe="/()'!,&$+=;@")


def key(text):
    """Compares names while ignoring case, punctuation and spaces."""
    return "".join(c for c in text.lower() if c.isalnum())


def ask(question, default):
    answer = input(f"  {question} [{default}]: ").strip()
    return answer or default


def read_duration(f):
    """Reads the length from the start of a WAV or FLAC file, as mm:ss."""
    head = f.read(4)
    if head == b"fLaC":
        f.read(4)
        bits = int.from_bytes(f.read(34)[10:18], "big")
        seconds = (bits & (2**36 - 1)) / (bits >> 44)
    elif head == b"RIFF":
        f.read(8)
        rate = size = 0
        while not size:
            name, length = struct.unpack("<4sI", f.read(8))
            if name == b"fmt ":
                rate = struct.unpack("<I", f.read(length + (length & 1))[8:12])[0]
            elif name == b"data":
                size = length
            else:
                f.seek(length + (length & 1), 1)
        seconds = size / rate
    else:
        return ""
    return f"{int(seconds // 60):02}:{int(seconds % 60):02}"


def duration(path):
    try:
        with path.open("rb") as f:
            return read_duration(f)
    except (OSError, struct.error, ZeroDivisionError):
        return ""


def online_duration(url):
    """Same, but only downloads the start of the song. Retries up to 3 times."""
    safe = urllib.parse.quote(url, safe=":/%()'!,&$+=;@?-._~")
    request = urllib.request.Request(safe, headers={"Range": "bytes=0-262143"})
    for attempt in range(3):
        try:
            with urllib.request.urlopen(request, timeout=30) as response:
                return read_duration(io.BytesIO(response.read(262144)))
        except (OSError, ValueError, struct.error, ZeroDivisionError) as error:
            problem = error
            time.sleep(2 * attempt + 1)
    print(f"  {url}: {problem}")
    return ""


def fill_durations(data):
    """Adds any missing song lengths. Returns True if it added some."""
    missing = [t for a in data["AllArtists"] for al in a["Albums"] for t in al["Tracks"]
               if not t.get("Duration") and t.get("URL") and t.get("Unreleased") != 1]
    if not missing:
        return False

    def find(track):
        match = re.search(r"/main/(.+)$", urllib.parse.unquote(track["URL"]))
        local = ROOT / match[1] if match else None
        if local and local.is_file():
            return duration(local)
        return online_duration(track["URL"])

    print(f"Getting the length of {len(missing)} songs...")
    failed = []
    with ThreadPoolExecutor(max_workers=8) as pool:
        for track, length in zip(missing, pool.map(find, missing)):
            if length:
                track["Duration"] = length
            else:
                failed.append(f"{track.get('ArtistName')} - {track.get('TrackName')}")
    if failed:
        print(f"Couldn't get {len(failed)}:")
        for name in failed:
            print("   ", name)
    return len(failed) < len(missing)


def itunes(url):
    with urllib.request.urlopen(url, timeout=10) as response:
        return json.load(response)["results"]


def look_up(artist, album):
    """Gets the track order and release year from iTunes. Returns (names, year)."""
    try:
        query = urllib.parse.urlencode({"term": f"{artist} {album}", "entity": "album", "limit": 10})
        matches = [a for a in itunes("https://itunes.apple.com/search?" + query)
                   if key(a["artistName"]) == key(artist) and key(a["collectionName"]).startswith(key(album))]
        if not matches:
            return [], ""
        best = min(matches, key=lambda a: len(a["collectionName"]))
        rows = itunes(f"https://itunes.apple.com/lookup?id={best['collectionId']}&entity=song")
        songs = sorted((r for r in rows if r.get("wrapperType") == "track"),
                       key=lambda r: (r.get("discNumber", 1), r.get("trackNumber", 0)))
        return [r["trackName"] for r in songs], best.get("releaseDate", "")[:4]
    except (OSError, ValueError, KeyError) as error:
        print("  Couldn't reach iTunes:", error)
        return [], ""


def colors(cover):
    """Picks two colors from the cover. Needs: pip install pillow"""
    try:
        from PIL import Image
        image = Image.open(cover).convert("RGB").resize((100, 100)).quantize(5).convert("RGB")
        found = [rgb for _, rgb in sorted(image.getcolors(10000), reverse=True)]
        main = found[0]
        other = max(found, key=lambda c: sum(abs(a - b) for a, b in zip(c, main)))
        return ["#%02X%02X%02X" % main, "#%02X%02X%02X" % other]
    except (ImportError, OSError):
        return ["#FFFFFF", "#000000"]


def make_album(artist, folder, files):
    print(f"\nNew album: {artist} / {folder.name}")
    name = ask("Album name", folder.name)
    order, year = look_up(artist, name)
    official = {key(n): (i, n) for i, n in enumerate(order)}
    files = sorted(files, key=lambda f: (official.get(key(f.stem), (len(order), ""))[0], f.stem.lower()))

    tracks = []
    for number, file in enumerate(files, 1):
        title = official.get(key(file.stem), (0, file.stem))[1]
        tracks.append({"ID": number, "TrackName": title, "ArtistName": artist, "AlbumName": name,
                       "URL": url_for(file), "Unreleased": 0, "Duration": duration(file)})
    for track in tracks:
        print(f"    {track['ID']:>2}. {track['TrackName']}")
    if not all(key(f.stem) in official for f in files):
        print("  Some songs weren't found on iTunes, so check the order above.")
        typed = ask("New order as numbers, like 3 1 2, or Enter to keep", "keep").split()
        if sorted(typed) == sorted(str(t["ID"]) for t in tracks):
            tracks = [tracks[int(n) - 1] for n in typed]
            for number, track in enumerate(tracks, 1):
                track["ID"] = number

    count = len(tracks)
    kind = ask("Type (Album, EP, Single)", "Single" if count <= 3 else "EP" if count <= 6 else "Album")
    year = ask("Release year", year or "Latest Release")
    cover = folder / "cover.jpg"
    animated = folder / "animatedCover.mp4"
    if not cover.exists():
        print("  Warning: there's no cover.jpg in this folder.")
    color1, color2 = colors(cover)
    return {"AlbumName": name, "Type": kind, "CoverURL": url_for(cover),
            "AnimatedCoverURL": url_for(animated) if animated.exists() else "",
            "Color1": color1, "Color2": color2, "DoNotSpawnAlbum": False, "WhiteOutlines": False,
            "Timer": {"ReleaseDate": year, "Timer": False, "Year": 0, "Month": 0, "Day": 0,
                      "Hour": 0, "Minute": 0, "Second": 0},
            "Tracks": tracks}


def main():
    if not JSON_PATH.exists():
        sys.exit("Put this script in the same folder as AllArtists.json.")
    data = json.loads(JSON_PATH.read_text(encoding="utf-8-sig"))

    # Folders already in the JSON, taken from the song links, so renamed albums still match
    known, changed = set(), False
    for artist in data["AllArtists"]:
        for album in artist["Albums"]:
            for track in album["Tracks"]:
                url = urllib.parse.unquote(track.get("URL") or "")
                match = re.search(r"/main/(.+)/([^/]+)$", url)
                if not match:
                    continue
                known.add(match[1].lower())

    new_artists = []
    for artist_folder in sorted(p for p in ROOT.iterdir() if p.is_dir() and not p.name.startswith(".")):
        for folder in sorted(p for p in artist_folder.iterdir() if p.is_dir()):
            files = [f for f in folder.iterdir() if f.suffix.lower() in AUDIO]
            if not files or folder.relative_to(ROOT).as_posix().lower() in known:
                continue
            artist = next((a for a in data["AllArtists"] if key(a["ArtistName"]) == key(artist_folder.name)), None)
            if artist is None:
                print(f"\nNew artist: {artist_folder.name}")
                color1, color2 = colors(artist_folder / "back.jpg")
                artist = {"ArtistName": ask("Artist name", artist_folder.name),
                          "Genre": ask("Genre (Pop, Alternative, K-Pop)", "Pop"),
                          "BackgroundURL": url_for(artist_folder / "back.jpg"),
                          "Color1": color1, "Color2": color2, "Albums": []}
                data["AllArtists"].append(artist)  # at the end, so other artists keep their position
                new_artists.append(artist["ArtistName"])
            artist["Albums"].insert(0, make_album(artist["ArtistName"], folder, files))  # newest first
            changed = True

    if fill_durations(data):
        changed = True

    if not changed:
        print("Nothing new to add.")
        return
    shutil.copy(JSON_PATH, JSON_PATH.with_suffix(".json.bak"))
    JSON_PATH.write_text(json.dumps(data, indent=4, ensure_ascii=False), encoding="utf-8")
    print("\nSaved AllArtists.json (old copy: AllArtists.json.bak).")
    for name in new_artists:
        print(f"Remember to add an artist card in Unity for {name}.")


if __name__ == "__main__":
    main()