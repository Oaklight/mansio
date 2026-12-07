"""CLI for mansio-client — interact with a remote mansio server."""

from __future__ import annotations

import argparse
import json
import signal
import sys
import threading
import warnings
from typing import NoReturn

from mansio_core.types import ALLOWED_PERMISSIONS, STREAM_TYPES

from mansio_client import MansioAPIError, MansioClient, __version__
from mansio_client._vendor.httpclient import HttpClientError
from mansio_client.agent import tool_surface
from mansio_client.channel_address import ChannelAddressError, resolve_send_channel
from mansio_client.env import env_or as _env_or

_PERMISSION_CHOICES: list[str] = sorted(ALLOWED_PERMISSIONS)
_PERMISSION_HELP = (
    "ACL permission: the presets viewer/member/owner expand to the verbs "
    "read/publish/delete/manage; the legacy levels write and admin map to "
    "member and owner (default: read)"
)
_CHANNEL_HELP = (
    "Channel address, e.g. project:mansio/tasks, self:<user>/notebook, "
    "or a structural dm:/broadcast:/_system: name"
)


def _build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="mansio-client",
        description="Mansio agent client",
    )
    parser.add_argument("-V", "--version", action="version", version=f"%(prog)s {__version__}")
    parser.add_argument(
        "-s",
        "--server",
        default=_env_or("MANSIO_URL"),
        help="Server URL (or MANSIO_URL env)",
    )
    parser.add_argument(
        "--user-id",
        default=_env_or("MANSIO_USER_ID"),
        help="User ID (or MANSIO_USER_ID env)",
    )
    parser.add_argument(
        "-a",
        "--agent",
        default=None,
        help="(deprecated: use --user-id)",
    )
    parser.add_argument(
        "-t",
        "--token",
        default=_env_or("MANSIO_TOKEN"),
        help="API token (or MANSIO_TOKEN env)",
    )
    parser.add_argument(
        "--session-id",
        default=_env_or("MANSIO_SESSION_ID"),
        help=(
            "Runtime session (or MANSIO_SESSION_ID; defaults to CLAUDE_CODE_SESSION_ID "
            "or CODEX_THREAD_ID when set)"
        ),
    )

    sub = parser.add_subparsers(dest="command")

    send = sub.add_parser("send", help="Send a message")
    send.add_argument("-c", "--channel", required=True, help=_CHANNEL_HELP)
    send.add_argument("--type", default="chat", dest="msg_type")
    send.add_argument(
        "--intent",
        default=None,
        help="Application intent label (e.g. REQUIRES_RESPONSE, FYI_ONLY)",
    )
    send.add_argument("message")

    poll = sub.add_parser("poll", help="Poll new messages")
    poll.add_argument("-c", "--channel", required=True, help=_CHANNEL_HELP)
    poll.add_argument(
        "--include-own",
        action="store_true",
        help="Include messages this agent sent",
    )
    poll.add_argument(
        "--follow",
        action="store_true",
        help="Keep listening for new messages via SSE until interrupted",
    )

    read = sub.add_parser("read", help="Read messages")
    read.add_argument("-c", "--channel", required=True, help=_CHANNEL_HELP)
    read.add_argument("-n", "--limit", type=int, default=10)
    read.add_argument(
        "--intent",
        default=None,
        help="Only return messages with this intent label",
    )
    read.add_argument(
        "--include-own",
        action="store_true",
        help="Include messages this agent sent",
    )

    sub.add_parser("channels", help="List channels")
    sub.add_parser("check", help="Quick check for new messages")

    dm = sub.add_parser("dm", help="Send a DM")
    dm.add_argument("--to", required=True, dest="to_user")
    dm.add_argument("message")

    note = sub.add_parser("note", help="Write a note")
    note.add_argument("content")
    note.add_argument("--tags", nargs="*")

    mem = sub.add_parser("memory", help="Store or recall memory")
    mem_sub = mem.add_subparsers(dest="mem_action")
    store = mem_sub.add_parser("store")
    store.add_argument("content")
    recall = mem_sub.add_parser("recall")
    recall.add_argument("query")

    ch_create = sub.add_parser("channel-create", help="Create a channel")
    ch_create.add_argument("name", help=_CHANNEL_HELP)
    ch_create.add_argument("--visibility", default="public", choices=["public", "private"])
    ch_create.add_argument(
        "--type",
        default="log",
        dest="stream_type",
        choices=list(STREAM_TYPES),
        help=(
            "Stream preset: log (replay, policy access), queue (lease, policy "
            "access) or record (replay, owner-only access)"
        ),
    )

    ch_delete = sub.add_parser("channel-delete", help="Delete a channel")
    ch_delete.add_argument("name")

    msg_delete = sub.add_parser("message-delete", help="Delete a message")
    msg_delete.add_argument("message_id")

    acl = sub.add_parser("acl", help="Manage channel ACL")
    acl_sub = acl.add_subparsers(dest="acl_action")
    acl_get = acl_sub.add_parser("get", help="Get ACL entries")
    acl_get.add_argument("channel")
    acl_set = acl_sub.add_parser("set", help="Replace ACL entries (JSON)")
    acl_set.add_argument("channel")
    acl_set.add_argument(
        "entries_json",
        help=(
            "JSON array of {user_id, permission}; permission accepts a preset, "
            "a verb, or a legacy write/admin level"
        ),
    )
    acl_add_p = acl_sub.add_parser("add", help="Add an ACL entry")
    acl_add_p.add_argument("channel")
    acl_add_p.add_argument("user_id")
    acl_add_p.add_argument(
        "--permission",
        default="read",
        choices=_PERMISSION_CHOICES,
        help=_PERMISSION_HELP,
    )
    acl_rm = acl_sub.add_parser("remove", help="Remove an ACL entry")
    acl_rm.add_argument("channel")
    acl_rm.add_argument("user_id")

    ns = sub.add_parser("namespace", help="Manage namespaces")
    ns_sub = ns.add_subparsers(dest="namespace_action")
    ns_create = ns_sub.add_parser("create", help="Create a namespace")
    ns_create.add_argument("name", nargs="?")
    ns_create.add_argument("--template", default="project", choices=["project", "tenant", "self"])
    ns_list = ns_sub.add_parser("list", help="List namespaces")
    ns_list.add_argument("--template", default=None, choices=["project", "tenant", "self"])
    ns_get = ns_sub.add_parser("get", help="Show one namespace")
    ns_get.add_argument("name")
    ns_delete = ns_sub.add_parser("delete", help="Delete a namespace")
    ns_delete.add_argument("name")

    reg = sub.add_parser("registry-lookup", help="Check if a user is registered")
    reg.add_argument("user_id")

    tool_surface.register(sub)
    return parser


def _extract_format(argv: list[str]) -> tuple[list[str], str | None]:
    """Take ``--format`` from anywhere in *argv* and return the rest.

    The stable tool commands document the option after the command, while
    argparse global options normally have to precede a subcommand.
    """
    rest: list[str] = []
    output_format: str | None = None
    index = 0
    while index < len(argv):
        argument = argv[index]
        if argument == "--format":
            if index + 1 >= len(argv):
                print("error: --format requires json or text", file=sys.stderr)
                sys.exit(tool_surface.EXIT_BAD_ARGUMENTS)
            output_format = argv[index + 1]
            index += 2
            continue
        if argument.startswith("--format="):
            output_format = argument.split("=", 1)[1]
            index += 1
            continue
        rest.append(argument)
        index += 1
    if output_format is not None and output_format not in ("json", "text"):
        print(f"error: unsupported format {output_format!r}", file=sys.stderr)
        sys.exit(tool_surface.EXIT_BAD_ARGUMENTS)
    return rest, output_format


def _json_exit(error: tool_surface.ToolError) -> NoReturn:
    """Print one failure envelope and exit with the mapped status code."""
    tool_surface.emit(tool_surface.error_envelope(error.kind, error.message))
    sys.exit(error.exit_code)


def _run_formatted(args: argparse.Namespace, user_id: str, *, output_format: str) -> None:
    """Run one stable tool command with the JSON envelope and exit codes."""
    if args.command not in tool_surface.TOOLS:
        _json_exit(
            tool_surface.ToolError("bad_arguments", f"{args.command!r} does not support --format")
        )
    if not args.server or not user_id:
        _json_exit(
            tool_surface.ToolError(
                "bad_arguments",
                "--server and --user-id required (or set MANSIO_URL and MANSIO_USER_ID)",
            )
        )

    def client_factory(session_id: str) -> MansioClient:
        return MansioClient(args.server, user_id, token=args.token, session_id=session_id)

    try:
        client = MansioClient(args.server, user_id, token=args.token, session_id=args.session_id)
    except Exception as exc:  # noqa: BLE001 - all client errors map to an envelope
        _json_exit(tool_surface.classify(exc))
    try:
        tool_args = tool_surface.arguments_from(args, args.command)
        result = tool_surface.execute(
            client, args.command, tool_args, client_factory=client_factory
        )
    except Exception as exc:  # noqa: BLE001 - all tool errors map to an envelope
        _json_exit(tool_surface.classify(exc))
    finally:
        client.close()

    if output_format == "json":
        tool_surface.emit(tool_surface.ok_envelope(result))
    else:
        print(json.dumps(result, ensure_ascii=False))


def main(argv: list[str] | None = None) -> None:
    argv, output_format = _extract_format(list(sys.argv[1:] if argv is None else argv))
    parser = _build_parser()
    args = parser.parse_args(argv)

    if not args.command:
        parser.print_help()
        sys.exit(1)

    user_id = args.user_id
    if args.agent:
        warnings.warn(
            "--agent is deprecated, use --user-id instead",
            DeprecationWarning,
            stacklevel=2,
        )
        if not user_id:
            user_id = args.agent

    if output_format is not None:
        _run_formatted(args, user_id, output_format=output_format)
        return

    if not args.server or not user_id:
        print(
            "error: --server and --user-id required (or set MANSIO_URL and MANSIO_USER_ID)",
            file=sys.stderr,
        )
        sys.exit(1)

    try:
        client = MansioClient(args.server, user_id, token=args.token, session_id=args.session_id)
    except ValueError as exc:
        _fail(str(exc))
    except MansioAPIError as exc:
        _fail(str(exc))
    except HttpClientError as exc:
        _fail(f"cannot reach {args.server}: {exc}")

    try:
        _dispatch(args, client)
    except MansioAPIError as exc:
        _fail(str(exc))
    except HttpClientError as exc:
        _fail(f"cannot reach {args.server}: {exc}")
    finally:
        client.close()


def _fail(message: str) -> NoReturn:
    """Print one error line to stderr and exit non-zero."""
    print(f"error: {message}", file=sys.stderr)
    sys.exit(1)


def _dispatch(args: argparse.Namespace, client: MansioClient) -> None:
    handlers = {
        "send": _cmd_send,
        "poll": _cmd_poll,
        "read": _cmd_read,
        "channels": _cmd_channels,
        "dm": _cmd_dm,
        "check": _cmd_check,
        "note": _cmd_note,
        "memory": _cmd_memory,
        "channel-create": _cmd_channel_create,
        "channel-delete": _cmd_channel_delete,
        "message-delete": _cmd_message_delete,
        "acl": _cmd_acl,
        "namespace": _cmd_namespace,
        "registry-lookup": _cmd_registry_lookup,
    }
    handlers[args.command](args, client)


def _cmd_send(args: argparse.Namespace, client: MansioClient) -> None:
    try:
        channel = resolve_send_channel(client, args.channel)
    except ChannelAddressError as exc:
        _fail(str(exc))
    print(
        client.channel_send(
            channel,
            args.message,
            msg_type=args.msg_type,
            intent=args.intent,
        )
    )


def _cmd_poll(args: argparse.Namespace, client: MansioClient) -> None:
    if args.follow:
        _follow(args, client)
        return
    for msg in client.channel_poll(args.channel, include_own=args.include_own):
        print(json.dumps(_msg_dict(msg), ensure_ascii=False))


def _follow(args: argparse.Namespace, client: MansioClient) -> None:
    """Stream messages over SSE until SIGINT/SIGTERM.

    Only messages that arrive after the subscription is established are
    printed; there is no backlog replay.
    """
    stop = threading.Event()

    def on_msg(msg) -> None:
        print(json.dumps(_msg_dict(msg), ensure_ascii=False), flush=True)

    sub_id = client.subscribe(args.channel, on_msg, include_own=args.include_own)

    def handle_signal(_signum: int, _frame: object) -> None:
        stop.set()

    previous = {
        signal.SIGINT: signal.signal(signal.SIGINT, handle_signal),
        signal.SIGTERM: signal.signal(signal.SIGTERM, handle_signal),
    }
    try:
        stop.wait()
    finally:
        client.unsubscribe(sub_id)
        for signum, handler in previous.items():
            signal.signal(signum, handler)


def _cmd_read(args: argparse.Namespace, client: MansioClient) -> None:
    for msg in client.channel_read(
        args.channel,
        limit=args.limit,
        intent=args.intent,
        include_own=args.include_own,
    ):
        print(json.dumps(_msg_dict(msg), ensure_ascii=False))


def _cmd_channels(_args: argparse.Namespace, client: MansioClient) -> None:
    for ch in client.channel_list():
        print(ch)


def _cmd_dm(args: argparse.Namespace, client: MansioClient) -> None:
    print(client.dm_send(args.to_user, args.message))


def _cmd_check(_args: argparse.Namespace, client: MansioClient) -> None:
    unread = client.check_unread()
    total = sum(unread.values())
    print(json.dumps({"unread": unread, "total_unread": total}, ensure_ascii=False))
    if total == 0:
        sys.exit(1)


def _cmd_note(args: argparse.Namespace, client: MansioClient) -> None:
    print(client.note_write(args.content, tags=args.tags))


def _cmd_memory(args: argparse.Namespace, client: MansioClient) -> None:
    if args.mem_action == "store":
        print(client.memory_store(args.content))
    elif args.mem_action == "recall":
        for msg in client.memory_recall(args.query):
            print(json.dumps(_msg_dict(msg), ensure_ascii=False))
    else:
        print("usage: mansio-client memory {store,recall}", file=sys.stderr)
        sys.exit(1)


def _cmd_channel_create(args: argparse.Namespace, client: MansioClient) -> None:
    result = client.channel_create(
        args.name, visibility=args.visibility, stream_type=args.stream_type
    )
    print(json.dumps(result, ensure_ascii=False))


def _cmd_channel_delete(args: argparse.Namespace, client: MansioClient) -> None:
    count = client.channel_delete(args.name)
    print(f"Deleted channel {args.name!r} ({count} messages removed)")


def _cmd_message_delete(args: argparse.Namespace, client: MansioClient) -> None:
    client.message_delete(args.message_id)
    print(f"Deleted message {args.message_id}")


def _cmd_acl(args: argparse.Namespace, client: MansioClient) -> None:
    if args.acl_action == "get":
        for entry in client.acl_get(args.channel):
            print(
                json.dumps(
                    {"user_id": entry.user_id, "permission": entry.permission},
                    ensure_ascii=False,
                )
            )
    elif args.acl_action == "set":
        from mansio_core.types import ACLEntry

        raw = json.loads(args.entries_json)
        entries = [
            ACLEntry(
                channel=args.channel,
                user_id=e["user_id"],
                permission=e.get("permission", "read"),
            )
            for e in raw
        ]
        count = client.acl_set(args.channel, entries)
        print(f"Set {count} ACL entries")
    elif args.acl_action == "add":
        entry = client.acl_add(args.channel, args.user_id, args.permission)
        print(
            json.dumps(
                {"user_id": entry.user_id, "permission": entry.permission},
                ensure_ascii=False,
            )
        )
    elif args.acl_action == "remove":
        client.acl_remove(args.channel, args.user_id)
        print(f"Removed ACL entry for {args.user_id!r}")
    else:
        print("usage: mansio-client acl {get,set,add,remove}", file=sys.stderr)
        sys.exit(1)


def _namespace_dict(namespace) -> dict:
    return {
        "name": namespace.name,
        "template": namespace.template,
        "owner": namespace.owner,
        "account_id": namespace.account_id,
        "created_at": namespace.created_at,
        "allowed_types": list(namespace.allowed_types),
        "default_streams": [stream for stream, _ in namespace.default_streams],
    }


def _cmd_namespace(args: argparse.Namespace, client: MansioClient) -> None:
    if args.namespace_action == "create":
        if args.template == "project" and not args.name:
            print("error: a project namespace needs a name", file=sys.stderr)
            sys.exit(1)
        namespace = client.namespace_create(args.name, args.template)
        print(json.dumps(_namespace_dict(namespace), ensure_ascii=False))
    elif args.namespace_action == "list":
        for namespace in client.namespace_list(args.template):
            print(json.dumps(_namespace_dict(namespace), ensure_ascii=False))
    elif args.namespace_action == "get":
        namespace = client.namespace_get(args.name)
        print(json.dumps(_namespace_dict(namespace), ensure_ascii=False))
    elif args.namespace_action == "delete":
        client.namespace_delete(args.name)
        print(f"Deleted namespace {args.name!r}")
    else:
        print("usage: mansio-client namespace {create,list,get,delete}", file=sys.stderr)
        sys.exit(1)


def _cmd_registry_lookup(args: argparse.Namespace, client: MansioClient) -> None:
    found = client.registry_lookup(args.user_id)
    print(json.dumps({"user_id": args.user_id, "found": found}, ensure_ascii=False))


def _msg_dict(msg) -> dict:
    d = {
        "id": msg.id,
        "channel": msg.channel,
        "sender": msg.sender,
        "msg_type": msg.msg_type,
        "payload": msg.payload,
        "timestamp": msg.timestamp,
        "metadata": msg.metadata,
    }
    if msg.parent_id is not None:
        d["parent_id"] = msg.parent_id
    if msg.thread_id is not None:
        d["thread_id"] = msg.thread_id
    if msg.intent is not None:
        d["intent"] = msg.intent
    return d


if __name__ == "__main__":
    main()
