"""The `datman` command: a thin layer over the functions of the `datman` package.

    datman setup                 once per computer: where the data lives and who you are
    datman ls cavity -t good     find entries; show, open, note, rename, tag, star and hide work on one
    datman batch -t todo --hide  the same change to every entry that is found
    datman sync                  catch up with the remote after working offline
"""

from __future__ import annotations

import argparse
import dataclasses
import os
import subprocess
import sys
import warnings
from collections.abc import Callable, Iterator, Mapping
from contextlib import contextmanager
from pathlib import Path
from typing import TYPE_CHECKING, Any

from . import updates
from ._util import clean_tags, human_size, parse_time, shown, walk_files, whoami
from .errors import AmbiguousId, ConfigError, DatmanError, DatmanWarning, EntryNotFound

if TYPE_CHECKING:
    from .config import Config
    from .draft import Draft
    from .entry import Entry
    from .query import Entries

REPOSITORY = f"git+{updates.UPSTREAM}"
OVERRIDES = ("DATMAN_LOCAL", "DATMAN_REMOTE", "DATMAN_AUTHOR", "DATMAN_PROJECT")
BATCH_SHOWN = 10  # entries that `datman batch` lists before it asks

Command = Callable[[argparse.Namespace], int]


def main(argv: list[str] | None = None) -> int:
    """Run the `datman` command and return its exit status."""
    _safe_output()
    parser = _parser()
    try:
        args = parser.parse_args(argv)
        if not hasattr(args, "run"):
            parser.print_help()
            return 0
        with _plain_warnings():
            return args.run(args)
    except SystemExit as stop:  # argparse has printed the help, the version, or what is wrong with the arguments
        return stop.code if isinstance(stop.code, int) else int(stop.code is not None)
    except DatmanError as error:
        print(f"datman: {error}", file=sys.stderr)
        return 1
    except KeyboardInterrupt:
        print("datman: interrupted", file=sys.stderr)
        return 130


# --- the commands and their arguments -----------------------------------------------------


def _parser() -> argparse.ArgumentParser:
    import datman

    parser = argparse.ArgumentParser(
        prog="datman",
        description="Sealed, searchable storage for research data.",
        epilog="`datman COMMAND -h` explains one command. An ID may be shortened to its first characters.",
    )
    parser.add_argument("--version", action="version", version=f"datman {datman.__version__}")
    commands = parser.add_subparsers(title="commands", metavar="COMMAND")

    def command(name: str, run: Command, summary: str) -> argparse.ArgumentParser:
        sub = commands.add_parser(name, help=summary, description=summary[0].upper() + summary[1:] + ".")
        sub.set_defaults(run=run, wrong=sub.error)  # wrong(message): arguments that do not go together, said as argparse does
        return sub

    def entry_command(name: str, run: Command, summary: str) -> argparse.ArgumentParser:
        sub = command(name, run, summary)
        sub.add_argument("id", metavar="ID", help="entry id, or enough of its first characters")
        return sub

    sub = command("setup", _setup, "set up this computer: the data folders and your name")
    sub.add_argument("--local", metavar="PATH", help="data folder on this computer")
    remote = sub.add_mutually_exclusive_group()
    remote.add_argument("--remote", metavar="PATH", help="data folder on the backed-up network drive")
    remote.add_argument("--no-remote", action="store_true", help="keep the data on this computer only")
    sub.add_argument("--author", metavar="NAME", help="your name, written into every entry")

    sub = command("init", _init, "fix the name of the project in this folder (writes datman.toml)")
    sub.add_argument("name", nargs="?", help="project name (default: the name of the folder)")

    command("status", _status, "show the configuration and what is stored")

    sub = command("ls", _ls, "list entries: the important ones first, then the newest")
    _add_filters(sub, limit=30)

    entry_command("show", _show, "show everything about one entry")
    entry_command("open", _open, "open the folder of an entry in the file manager")

    sub = entry_command("note", _note, "add a note to an entry, or rewrite or remove one of its notes")
    sub.add_argument("text", nargs="*", metavar="TEXT", help="the note")
    which = sub.add_mutually_exclusive_group()
    which.add_argument(
        "--edit",
        nargs="+",
        action=_EditNote,
        metavar=("N", "TEXT"),
        help="replace the text of note N, the number `datman show` gives it (1: the first, -1: the last)",
    )
    which.add_argument("--remove", type=_note_number, metavar="N", help="take note N away")
    sub = entry_command("rename", _rename, "give an entry another name (its id and its folder stay as they are)")
    sub.add_argument("name", nargs="+", metavar="NAME", help="the new name")
    sub = entry_command("tag", _tag, "add tags to an entry")
    sub.add_argument("tags", nargs="+", metavar="TAG")
    sub = entry_command("untag", _untag, "remove tags from an entry")
    sub.add_argument("tags", nargs="+", metavar="TAG")

    sub = command("star", _star, "mark entries as important (priority 1): they are listed first")
    sub.add_argument("ids", nargs="+", metavar="ID")
    sub = command("hide", _hide, "mark entries as abandoned (priority -1): they are no longer listed")
    sub.add_argument("ids", nargs="+", metavar="ID")
    sub = entry_command("priority", _priority, "set the priority of an entry")
    sub.add_argument("level", type=int, metavar="LEVEL", help="above 0: important, 0: normal, below 0: hidden")

    sub = command("batch", _batch, "make the same change to every entry that matches (it lists them and asks first)")
    _add_filters(sub, limit=None, close=False)
    sub.add_argument("--add-tag", action="append", default=[], type=_tags, metavar="TAG", help="add this tag")
    sub.add_argument("--remove-tag", action="append", default=[], type=_tags, metavar="TAG", help="remove this tag")
    level = sub.add_mutually_exclusive_group()
    level.add_argument("--star", action="store_true", help="mark as important (priority 1)")
    level.add_argument("--hide", action="store_true", help="mark as abandoned (priority -1)")
    level.add_argument("--priority", type=int, metavar="LEVEL", help="above 0: important, 0: normal, below 0: hidden")
    sub.add_argument("--note", type=_note_text, metavar="TEXT", help="add this note")
    sub.add_argument("-y", "--yes", action="store_true", help="change without asking")

    sub = command("sync", _sync, "bring this computer and the remote in step")
    _add_scope(sub, usual="every project")
    sub.add_argument("--deep", action="store_true", help="compare every entry instead of trusting the folder times")
    sub.add_argument(
        "--pull",
        choices=("stubs", "full", "none"),
        default="stubs",
        help="what to bring here of entries made elsewhere: record and preview (default), everything, or nothing",
    )

    entry_command("fetch", _fetch, "bring the data files of an entry to this computer")

    sub = command("verify", _verify, "check entries against their checksums")
    _add_scope(sub)
    sub.add_argument("--remote", action="store_true", help="check the copies on the remote instead")
    sub.add_argument("--quick", action="store_true", help="compare file sizes only, without reading the files")

    sub = command("drafts", _drafts, "list entries that were started but never sealed")
    action = sub.add_mutually_exclusive_group()
    action.add_argument("--seal", metavar="ID", help="seal this draft as it is")
    action.add_argument("--discard", metavar="ID", help="delete this draft and the files in it")
    sub.add_argument("-y", "--yes", action="store_true", help="discard without asking")

    sub = command("gui", _gui, "browse, compare and annotate the entries of this computer in the browser")
    sub.add_argument("--port", type=int, metavar="N", help="the port to serve on (default: the one of last time)")
    sub.add_argument("--no-browser", action="store_true", help="print the address and open no browser")

    sub = command("gallery", _gallery, "write a single page with the previews of the entries, to keep, and open it")
    _add_filters(sub, limit=None)
    sub.add_argument("-o", "--output", metavar="FILE", help="where to write the page (default: a temporary file)")

    sub = command("update", _update, "install the newest datman from where this one came from")
    sub.add_argument("--force", action="store_true", help="reinstall even if this is the newest version")
    command("changelog", _changelog, "show what changed in each version of datman")
    return parser


def _add_scope(sub: argparse.ArgumentParser, usual: str = "the project of the current folder") -> None:
    scope = sub.add_mutually_exclusive_group()
    scope.add_argument("-p", "--project", metavar="PROJECT", help=f"only this project (default: {usual})")
    scope.add_argument("-A", "--all-projects", action="store_true", help="every project")


def _add_filters(sub: argparse.ArgumentParser, limit: int | None, close: bool = True) -> None:
    """The arguments that choose entries. `close`: whether close matches stand in when nothing matches exactly."""
    most = f"default {limit}" if limit else "default: all"
    sub.add_argument("text", nargs="*", metavar="TEXT", help="words that must all occur in the name, tags, notes, metadata, id, project or author")
    sub.add_argument(
        "-z",
        "--fuzzy",
        action="store_true",
        help=f"also {'list' if close else 'take'} entries that hold TEXT only loosely: mistyped or punctuated differently "
        + ("(without -z they are listed when nothing matches exactly)" if close else "(without -z they are never taken)"),
    )
    _add_scope(sub)
    sub.add_argument("-t", "--tag", action="append", default=[], metavar="TAG", help="carrying this tag")
    sub.add_argument(
        "-T",
        "--not-tag",
        action="append",
        default=[],
        metavar="TAG",
        help="not carrying this tag (the same as -t '!TAG', which Git Bash takes in single quotes only)",
    )
    sub.add_argument("--since", type=_moment, metavar="D", help="created at or after, e.g. 2026-12-16 or 2026-12-16T21:30")
    sub.add_argument("--until", type=_moment, metavar="D", help="created up to this day (all of it) or time")
    sub.add_argument("--author", metavar="A", help="saved by this author")
    sub.add_argument("--hidden", action="store_true", help="include hidden entries (priority below 0)")
    sub.add_argument("--starred", action="store_true", help="only important entries (priority 1 or higher)")
    sub.add_argument("-n", "--limit", type=_count, default=limit, metavar="N", help=f"at most N entries, 0 for all ({most})")
    sub.add_argument("--remote", action="store_true", help="also look on the remote, not only on this computer")


def _moment(text: str) -> str:
    """A date or time as typed; checked here so that a typo is reported as a wrong argument."""
    try:
        parse_time(text)
    except (ValueError, OverflowError, OSError):
        raise argparse.ArgumentTypeError(f"{text!r} is not a date or time like 2026-12-16 or 2026-12-16T21:30") from None
    return text


def _count(text: str) -> int:
    if not text.isdecimal():
        raise argparse.ArgumentTypeError(f"{text!r} is not a number of entries")
    return int(text)


def _note_number(text: str) -> int:
    try:
        return int(text)
    except ValueError:
        raise argparse.ArgumentTypeError(f"{text!r} is not the number of a note (1: the first, -1: the last)") from None


class _EditNote(argparse.Action):
    """`--edit N TEXT...`: the number of a note, then the words of its new text, kept as (number, words).

    The words belong to the option so that they may follow it on every Python: the argparse of 3.11
    takes no words for TEXT once an option stands between ID and them.
    """

    def __call__(self, parser: argparse.ArgumentParser, namespace: argparse.Namespace, values: Any, option_string: str | None = None) -> None:
        number, *words = values
        try:
            setattr(namespace, self.dest, (_note_number(number), words))
        except argparse.ArgumentTypeError as error:
            raise argparse.ArgumentError(self, str(error)) from None


def _tags(text: str) -> str:
    """One tag, or several with commas between them, as typed; checked here so that nothing is changed for a wrong one."""
    try:
        usable = bool(clean_tags(text))
    except ValueError:
        usable = False
    if not usable:
        raise argparse.ArgumentTypeError(f"{text!r} is not a tag")
    return text


def _note_text(text: str) -> str:
    if not text.strip():
        raise argparse.ArgumentTypeError("a note cannot be empty")
    return text


def _scope(args: argparse.Namespace) -> str | None:
    return "*" if args.all_projects else args.project


# --- finding and showing ------------------------------------------------------------------


def _find(args: argparse.Namespace, close: bool = True) -> Entries:
    """The entries that the filters of a command select.

    A search for words looks for loose matches in the same pass. They are listed along with the
    exact ones when asked for (-z), and in their place, with a note, when nothing matches exactly.
    With `close=False` they never stand in: a command that changes what it finds takes them with -z only.
    """
    import datman
    from datman.query import select

    text = " ".join(args.text) or None
    loose = text is not None and (close or args.fuzzy)
    found = datman.find(
        text,
        project=_scope(args),
        tags=[*args.tag, *(f"!{tag.lstrip('!-')}" for tag in args.not_tag)] or None,
        since=args.since,
        until=args.until,
        author=args.author,
        hidden=args.hidden,
        min_priority=1 if args.starred else None,
        root="all" if args.remote else "local",
        fuzzy=loose,
    )
    if loose and not args.fuzzy:
        exact = select(found, text=text, hidden=True)
        if exact or not found:
            found = exact
        else:
            print(f"no entry holds {text!r} exactly: these come close")
    return found[: args.limit] if args.limit else found


def _ls(args: argparse.Namespace) -> int:
    from datman import display

    entries = _find(args)
    print(display.entries_table(entries))
    if args.limit and len(entries) == args.limit:
        print(f"(the first {args.limit}: -n N lists more, -n 0 all)")
    return 0


def _show(args: argparse.Namespace) -> int:
    import datman
    from datman import display

    print(display.entry_text(datman.get(args.id)))
    return 0


def _open(args: argparse.Namespace) -> int:
    import datman

    folder = datman.get(args.id).folder
    print(shown(folder))
    _open_path(folder)
    return 0


def _gui(args: argparse.Namespace) -> int:
    from . import gui  # loaded here and nowhere else: a project that saves data pays nothing for the GUI

    try:
        return gui.run(port=args.port, browser=not args.no_browser)
    except OSError as error:
        raise DatmanError(f"the GUI cannot start: {error}") from None


def _gallery(args: argparse.Namespace) -> int:
    entries = _find(args)
    page = entries.gallery(args.output, open_browser=False)
    print(f"{len(entries)} {'entry' if len(entries) == 1 else 'entries'} in {shown(page)}")
    _open_path(page)
    return 0


def _open_path(path: Path) -> None:
    """Hand a folder or file to the program the system opens it with."""
    try:
        if sys.platform == "win32":
            os.startfile(path)
        else:
            subprocess.run(["open" if sys.platform == "darwin" else "xdg-open", str(path)], check=True)
    except (OSError, subprocess.CalledProcessError) as error:
        raise DatmanError(f"cannot open {shown(path)}: {error}") from None


# --- annotating ---------------------------------------------------------------------------


def _note(args: argparse.Namespace) -> int:
    import datman

    edited, words = args.edit or (None, [])
    text = " ".join([*args.text, *words]).strip()
    if args.remove is not None and text:
        args.wrong("--remove takes no TEXT")
    if args.remove is None and not text:
        args.wrong("the following arguments are required: TEXT")
    entry = datman.get(args.id)
    with _refusals():
        if edited is not None:
            entry.edit_note(edited, text)
        elif args.remove is not None:
            entry.remove_note(args.remove)
        else:
            entry.note(text)
    return _changed(entry)


def _rename(args: argparse.Namespace) -> int:
    import datman

    entry = datman.get(args.id)
    with _refusals():
        entry.rename(" ".join(args.name))
    return _changed(entry)


def _tag(args: argparse.Namespace) -> int:
    import datman

    entry = datman.get(args.id)
    with _refusals():
        entry.tag(*args.tags)
    return _changed(entry)


def _untag(args: argparse.Namespace) -> int:
    import datman

    entry = datman.get(args.id)
    with _refusals():
        entry.untag(*args.tags)
    return _changed(entry)


@contextmanager
def _refusals() -> Iterator[None]:
    """What an entry does not take (the number of a note it has not, an empty name, tag or note) is an error like any other."""
    try:
        yield
    except ValueError as error:
        raise DatmanError(str(error)) from None


def _star(args: argparse.Namespace) -> int:
    return _set_priority(args.ids, 1)


def _hide(args: argparse.Namespace) -> int:
    return _set_priority(args.ids, -1)


def _priority(args: argparse.Namespace) -> int:
    return _set_priority([args.id], args.level)


def _set_priority(idents: list[str], level: int) -> int:
    import datman

    entries = [datman.get(ident) for ident in idents]  # every id must be right before anything is changed
    for entry in entries:
        _changed(entry.set_priority(level))
    return 0


def _changed(entry: Entry) -> int:
    """Show an entry as it is now, which also confirms what a shortened id was taken for."""
    from datman import display

    print(display.entry_line(entry))
    return 0


def _batch(args: argparse.Namespace) -> int:
    from datman import display

    changes = _batch_changes(args)
    if not changes:
        args.wrong("nothing to change: give --add-tag, --remove-tag, --star, --hide, --priority or --note")
    entries = _find(args, close=False)
    if not entries:
        print("no entries match: nothing was changed")
        return 0
    one = len(entries) == 1
    print("1 entry matches" if one else f"{len(entries)} entries match")
    print(display.entries_table(entries, limit=BATCH_SHOWN))
    question = "Change this entry?" if one else f"Change these {len(entries)} entries?"
    if not args.yes and not (_interactive() and _confirmed(question)):
        print("nothing was changed (--yes changes without asking)")
        return 1
    failed: list[str] = []
    for _done, change in changes:  # every change is tried: an entry that refuses one does not keep the others from the rest
        try:
            change(entries)
        except DatmanError as error:
            failed.append(str(error))
    if failed:
        raise DatmanError("\n".join(dict.fromkeys(failed)))
    print(f"{'1 entry' if one else f'{len(entries)} entries'} changed: {'; '.join(done for done, _change in changes)}")
    return 0


def _batch_changes(args: argparse.Namespace) -> list[tuple[str, Callable[[Entries], Any]]]:
    """What `datman batch` was asked to do, in the order it is done: each change with the words that report it."""
    add, remove = clean_tags(args.add_tag), clean_tags(args.remove_tag)
    level = 1 if args.star else -1 if args.hide else args.priority
    changes: list[tuple[str, Callable[[Entries], Any]]] = []
    if add:
        changes.append((f"tagged {', '.join(add)}", lambda entries: entries.tag(*add)))
    if remove:
        changes.append((f"untagged {', '.join(remove)}", lambda entries: entries.untag(*remove)))
    if level is not None:
        changes.append((f"priority {level}", lambda entries: entries.set_priority(level)))
    if args.note is not None:
        changes.append(("note added", lambda entries: entries.note(args.note)))
    return changes


# --- the two roots ------------------------------------------------------------------------


def _sync(args: argparse.Namespace) -> int:
    import datman

    def show(action: str, entry_id: str) -> None:
        print(f"{action:<9}{entry_id}", flush=True)

    report = datman.sync(project=_scope(args), pull=args.pull, deep=args.deep, on_event=show)
    print(report)
    return 0 if report.ok else 1


def _fetch(args: argparse.Namespace) -> int:
    import datman

    entry = datman.fetch(args.id)
    _changed(entry)
    print(f"the data is in {shown(entry.folder)}")
    return 0


def _verify(args: argparse.Namespace) -> int:
    import datman

    found = datman.verify(project=_scope(args), root="remote" if args.remote else "local", deep=not args.quick)
    damaged = {entry_id: problems for entry_id, problems in found.items() if problems}
    for entry_id, problems in damaged.items():
        print(entry_id)
        for problem in problems:
            print(f"  {problem}")
    if damaged:
        print(f"problems in {len(damaged)} {'entry' if len(damaged) == 1 else 'entries'}")
        return 1
    print("no problems found" + (" (sizes only: without --quick every file is read and compared)" if args.quick else ""))
    return 0


def _status(args: argparse.Namespace) -> int:
    import datman

    for label, text in _status_rows(datman.status()):
        print(f"{label:<9} {text}".rstrip())
    return 0


def _status_rows(status: Mapping[str, Any]) -> list[tuple[str, str]]:
    """A label and a text for every line of `datman status`. What this command does not know is shown as it comes."""
    left = dict(status)
    has_remote = bool(left.get("remote"))
    rows = [(key, shown(left.pop(key)) if key == "config" else _plain(left.pop(key))) for key in ("config", "author", "host") if key in left]
    if "local" in left:
        rows.append(("local", _root_text(left.pop("local"), left.pop("local_ready", None), "not set: run `datman setup`")))
    if "remote" in left:
        rows.append(("remote", _root_text(left.pop("remote"), left.pop("remote_ready", None), "none")))
    if "mirror" in left:
        mirror = left.pop("mirror")
        if has_remote:
            rows.append(("mirror", "on: an entry is copied to the remote when it is saved" if mirror else "off: `datman sync` copies"))
    if "project" in left:
        rows.append(("project", str(left.pop("project") or "none found for this folder")))
    if isinstance(left.get("entries"), Mapping):
        counts = left.pop("entries")
        total = str(sum(counts.values()))
        rows.append(("entries", f"{total} on this computer"))
        rows += [("", f"{count:>{len(total)}}  {project}") for project, count in sorted(counts.items())]
    if isinstance(left.get("drafts"), int):
        drafts = left.pop("drafts")
        rows.append(("drafts", f"{drafts} unfinished: `datman drafts` lists them" if drafts else "none"))
    if "unsynced" in left:
        rows.append(("unsynced", _unsynced_text(left.pop("unsynced"), has_remote)))
    return rows + [(str(key).replace("_", " "), _plain(value)) for key, value in left.items()]


def _root_text(folder: Any, ready: bool | None, missing: str) -> str:
    if not folder:
        return missing
    if ready is None:
        return shown(folder)
    return f"{shown(folder)}  ({'ready' if ready else 'not reachable, or not set up: `datman setup`'})"


def _unsynced_text(count: int | None, has_remote: bool) -> str:
    if not has_remote:
        return "there is no remote"
    if count is None:
        return "unknown while the remote cannot be reached"
    return f"{count} not on the remote yet: `datman sync`" if count else "none: everything is on the remote"


def _plain(value: Any) -> str:
    if isinstance(value, bool):
        return "yes" if value else "no"
    if value is None:
        return "-"
    if isinstance(value, Mapping):
        return ", ".join(f"{key}: {_plain(item)}" for key, item in value.items()) or "-"
    if isinstance(value, (list, tuple, set, frozenset)):
        return ", ".join(_plain(item) for item in value) or "-"
    return str(value)


# --- drafts -------------------------------------------------------------------------------


def _drafts(args: argparse.Namespace) -> int:
    import datman

    if args.seal is not None:
        entry = _draft(args.seal).seal()
        _changed(entry)
        print(f"sealed in {shown(entry.folder)}")
        return 0
    if args.discard is not None:
        return _discard(_draft(args.discard), args.yes)
    drafts = datman.drafts(project="*")
    for draft in drafts:
        print(_draft_line(draft))
        print(f"    {shown(draft.folder)}")
    if drafts:
        print("`datman drafts --seal ID` keeps one as an entry, `--discard ID` deletes it")
    else:
        print("no unfinished drafts")
    return 0


def _draft(ident: str) -> Draft:
    """The unfinished draft with this id, a unique beginning of it, or this folder name."""
    import datman

    ident = ident.strip()
    found = [draft for draft in datman.drafts(project="*") if draft.id.startswith(ident) or draft.folder.name == ident]
    if not ident or not found:
        raise EntryNotFound(f"no draft matches {ident!r}: `datman drafts` lists them")
    if len(found) > 1:
        raise AmbiguousId(f"{ident!r} matches {len(found)} drafts: give more characters")
    return found[0]


def _draft_line(draft: Draft) -> str:
    files = walk_files(draft.data)
    size = human_size(sum(path.stat().st_size for _name, path in files))
    content = f"{len(files)} file{'' if len(files) == 1 else 's'}, {size}" if files else "no files"
    return f"{draft.id}  {draft.created:%Y-%m-%d %H:%M}  {draft.project}  {draft.name}  ({content})"


def _discard(draft: Draft, sure: bool) -> int:
    print(_draft_line(draft))
    if not sure and not _confirmed(f"Delete this draft and the files in {shown(draft.folder)}?"):
        print("nothing was deleted (--yes discards without asking)")
        return 1
    draft.discard()
    print("discarded")
    return 0


def _confirmed(question: str) -> bool:
    try:
        return input(f"{question} [y/N] ").strip().lower() in ("y", "yes")
    except EOFError:  # nobody is there to answer
        return False


# --- setup --------------------------------------------------------------------------------


def _setup(args: argparse.Namespace) -> int:
    from datman.config import save_config
    from datman.roots import init_root

    current = _stored_config()
    asking = _interactive()
    given_local = _folder(args.local) if args.local else None  # what was typed is judged before anything is asked
    given_remote = _folder(args.remote) if args.remote else None
    if asking and not (args.local and (args.remote or args.no_remote) and args.author):
        print("Enter keeps the value in [brackets].")
    try:
        local = given_local or _ask_folder("Data folder on this computer", current.local, asking)
        if local is None:
            raise DatmanError("setup needs the data folder of this computer: datman setup --local PATH")
        if args.no_remote:
            remote = None
        else:
            remote = given_remote or _ask_folder("Data folder on the network drive ('none': no remote)", current.remote, asking)
        author = args.author or (_ask("Your name", current.author or whoami()[0]) if asking else current.author)
    except EOFError:
        raise DatmanError("setup was cancelled: nothing has changed") from None

    signature = author or whoami()[0]
    init_root(local, author=signature)
    trouble = _mark_remote(remote, signature) if remote else ""
    path = save_config(dataclasses.replace(current, local=local, remote=remote, author=author))

    print("datman is set up on this computer")
    print(f"  config  {shown(path)}")
    print(f"  local   {shown(local)}")
    print(f"  remote  {shown(remote) if remote else 'none: the data stays on this computer'}")
    print(f"  author  {author or signature + ' (your login name)'}")
    if trouble:
        print(f"{shown(remote)} {trouble}.")
        print("It is stored as the remote all the same; until it is set up, entries stay on this computer.")
        print("Once the folder is there, run `datman setup` again and then `datman sync`.")
    return 0


def _init(args: argparse.Namespace) -> int:
    from datman.config import pin_project

    name, path, written = pin_project(name=args.name)
    if written:
        print(f"this project is {name!r} from now on, whatever its folder is called")
        print(f"  wrote {shown(path)}: commit it, so that every computer uses the same name")
    else:
        print(f"this project is already named {name!r} in {shown(path)}")
    return 0


def _stored_config() -> Config:
    """The configuration file as it is: without the DATMAN_* variables of this shell, which must not end up in it."""
    from datman.config import Config, load_config

    shell = {name: os.environ.pop(name) for name in OVERRIDES if name in os.environ}
    try:
        return load_config()
    except ConfigError as error:  # setup is how a broken file gets repaired
        print(f"datman: {error}; starting from scratch", file=sys.stderr)
        return Config()
    finally:
        os.environ.update(shell)


def _interactive() -> bool:
    """Whether questions can be asked: only when a person sits at a terminal."""
    return sys.stdin is not None and sys.stdin.isatty()


def _ask(question: str, default: str = "") -> str:
    answer = input(f"{question} [{default}]: " if default else f"{question}: ")
    return answer.strip().strip("\"'").strip() or default


def _ask_folder(question: str, current: Path | None, asking: bool) -> Path | None:
    """The folder typed in reply: the current one for an empty reply, None for 'none'. Without asking, the current one."""
    if not asking:
        return current
    answer = _ask(question, shown(current) if current else "")
    return None if answer.lower() in ("", "none", "-") else _folder(answer)


def _folder(text: str) -> Path:
    """A folder as typed, made absolute. Not resolved: a mapped network drive keeps its letter.

    What a shell has damaged is refused (see `typed_folder`) before anything is created or stored.
    """
    from datman.config import typed_folder

    try:
        folder = typed_folder(os.path.expandvars(os.path.expanduser(text.strip().strip("\"'"))))
    except ValueError as error:
        raise DatmanError(f"{error}. Nothing was changed.") from None
    return Path(os.path.abspath(folder))


def _mark_remote(remote: Path, author: str) -> str:
    """Initialise the remote if it is there. Returns what is wrong with it, '' when it is ready."""
    from datman.roots import init_root

    try:
        if not remote.is_dir():
            return "does not exist (is the drive connected?) and was not created"
        init_root(remote, author=author)
    except (OSError, DatmanError) as error:
        return f"could not be set up ({error})"
    return ""


# --- update -------------------------------------------------------------------------------


def _update(args: argparse.Namespace) -> int:
    origin = _direct_url() or {}
    url = str(origin.get("url") or "")
    if url and isinstance(origin.get("vcs_info"), Mapping):
        found = updates.refresh(url)
        if found.get("latest") and not updates.is_newer(found["latest"]) and not args.force:
            print(f"datman {updates.installed()} is the newest version (--force reinstalls it)")
            return 0
        if found.get("changes"):
            print(f"{found['changes']}\n")
        release = f"@{found['tag']}" if found.get("tag") else ""
        source = f"{origin['vcs_info'].get('vcs') or 'git'}+{url}{release}"
        print(f"updating datman from {source}", flush=True)
        status = _run(_pip_install(source))
        print("datman was not updated: see above" if status else "datman is up to date: restart running notebooks to use it")
        return status
    if url and isinstance(origin.get("dir_info"), Mapping):
        folder = shown(_local_path(url))
        if origin["dir_info"].get("editable"):
            print(f"datman is installed in editable mode from {folder}: it already tracks that folder.")
            print("To update it, run `git pull` there.")
            return 0
        print(f"datman was installed as a copy of {folder}. To update it, run `git pull` there and then")
        print(f"  {_command_line(_pip_install(folder))}")
        return 1
    print("datman does not know where it was installed from. To get the newest version from its repository:")
    print(f"  {_command_line(_pip_install(REPOSITORY))}")
    return 1


def _command_line(command: list[str]) -> str:
    """A command for a person to paste: paths as `shown`, an argument with a space in double quotes."""
    return subprocess.list2cmdline([shown(part) for part in command])


def _pip_install(source: str) -> list[str]:
    return [sys.executable, "-m", "pip", "install", "--upgrade", "--force-reinstall", "--no-deps", source]


def _direct_url() -> dict[str, Any] | None:
    return updates.direct_url()


def _changelog(args: argparse.Namespace) -> int:
    ahead = updates.read_cache().get("changes") if updates.is_newer(updates.read_cache().get("latest")) else ""
    if ahead:
        print(f"Not installed yet (`datman update`):\n\n{ahead}\n\n{'-' * 60}\n")
    print(updates.local_changelog().strip() or "this installation carries no changelog")
    return 0


def _local_path(url: str) -> str:
    """The folder a file:// URL stands for."""
    from urllib.parse import urlsplit
    from urllib.request import url2pathname

    parts = urlsplit(url)
    if parts.scheme != "file":
        return url
    return url2pathname(f"//{parts.netloc}{parts.path}" if parts.netloc else parts.path)


def _run(command: list[str]) -> int:
    return subprocess.call(command)


# --- output -------------------------------------------------------------------------------


def _safe_output() -> None:
    """Keep printing from failing on text the terminal cannot show (a star, a name in another script).

    A console is written to as it is. A pipe or a file gets UTF-8 unless PYTHONIOENCODING says otherwise,
    and every line as soon as it is written: that is what a stand-alone Git Bash window and `| tee` read from.
    """
    for stream in (sys.stdout, sys.stderr):
        reconfigure = getattr(stream, "reconfigure", None)
        if reconfigure is None:
            continue
        if stream.isatty():
            reconfigure(errors="replace")
        elif os.environ.get("PYTHONIOENCODING"):
            reconfigure(errors="replace", line_buffering=True)
        else:
            reconfigure(encoding="utf-8", errors="replace", line_buffering=True)


@contextmanager
def _plain_warnings() -> Iterator[None]:
    """Show warnings as one line each, the way errors are shown."""

    def show(message: Warning | str, *_details: Any, **_more: Any) -> None:
        print(f"datman: warning: {message}", file=sys.stderr)

    with warnings.catch_warnings():
        warnings.simplefilter("always", DatmanWarning)
        warnings.showwarning = show
        yield


if __name__ == "__main__":
    sys.exit(main())
