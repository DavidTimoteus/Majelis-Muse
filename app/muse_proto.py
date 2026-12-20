"""Code-built protobuf descriptors for the muse.ai Hatch Noise tunnel.

Wire format (verified against nikships/muse-cli & chungvpn/musehub, MIT):
  NoiseTransportFrame { chunk_id, chunk_index, total_chunks, payload }
    -> hatch.noise.ServiceRequest / ServiceResponse { service, payload }
      -> hatch.noise.ServiceFrame { stream_id, oneof kind { request, response, body_chunk, reset } }
"""

from __future__ import annotations

from typing import Any

_CACHE: dict[str, Any] | None = None


def _add(msg, name: str, num: int, ftype: int, type_name: str | None = None, label: int = 1, oneof: int | None = None):
    f = msg.field.add()
    f.name, f.number, f.type, f.label = name, num, ftype, label
    if type_name:
        f.type_name = type_name
    if oneof is not None:
        f.oneof_index = oneof


def get_proto_classes() -> dict[str, Any]:
    global _CACHE
    if _CACHE is not None:
        return _CACHE
    try:
        from google.protobuf import descriptor_pb2, descriptor_pool, message_factory
    except ImportError as exc:
        raise RuntimeError("Paket google protobuf belum terpasang.") from exc

    F = descriptor_pb2.FieldDescriptorProto
    pool = descriptor_pool.DescriptorPool()

    tf = descriptor_pb2.FileDescriptorProto(name="noise_transport.proto", package="ingress_rev_proxy", syntax="proto3")
    frame = tf.message_type.add(name="NoiseTransportFrame")
    _add(frame, "chunk_id", 1, F.TYPE_INT64)
    _add(frame, "chunk_index", 2, F.TYPE_UINT32)
    _add(frame, "total_chunks", 3, F.TYPE_UINT32)
    _add(frame, "payload", 4, F.TYPE_BYTES)
    pool.Add(tf)

    env = descriptor_pb2.FileDescriptorProto(name="noise_envelope.proto", package="hatch.noise", syntax="proto3")
    svc = env.enum_type.add(name="ServiceType")
    for idx, name in enumerate(("SERVICE_DAEMON", "SERVICE_SENTINEL", "SERVICE_VAULT", "SERVICE_AUTHD", "SERVICE_SSH_ACCESS", "SERVICE_YOLK")):
        svc.value.add(name=name, number=idx)

    hdr = env.message_type.add(name="Header")
    _add(hdr, "key", 1, F.TYPE_STRING)
    _add(hdr, "value", 2, F.TYPE_STRING)

    req = env.message_type.add(name="ApplicationRequest")
    _add(req, "verb", 1, F.TYPE_STRING)
    _add(req, "path", 2, F.TYPE_STRING)
    _add(req, "headers", 3, F.TYPE_MESSAGE, ".hatch.noise.Header", F.LABEL_REPEATED)
    _add(req, "body", 4, F.TYPE_BYTES)
    _add(req, "end_body", 5, F.TYPE_BOOL)

    resp = env.message_type.add(name="ApplicationResponse")
    _add(resp, "status", 1, F.TYPE_INT32)
    _add(resp, "headers", 2, F.TYPE_MESSAGE, ".hatch.noise.Header", F.LABEL_REPEATED)
    _add(resp, "body", 3, F.TYPE_BYTES)
    _add(resp, "end_body", 4, F.TYPE_BOOL)

    chunk = env.message_type.add(name="BodyChunk")
    _add(chunk, "data", 1, F.TYPE_BYTES)
    _add(chunk, "end_body", 2, F.TYPE_BOOL)

    reset = env.message_type.add(name="Reset")
    _add(reset, "code", 1, F.TYPE_INT32)
    _add(reset, "reason", 2, F.TYPE_STRING)

    sframe = env.message_type.add(name="ServiceFrame")
    _add(sframe, "stream_id", 1, F.TYPE_INT64)
    sframe.oneof_decl.add(name="kind")
    _add(sframe, "request", 2, F.TYPE_MESSAGE, ".hatch.noise.ApplicationRequest", oneof=0)
    _add(sframe, "response", 3, F.TYPE_MESSAGE, ".hatch.noise.ApplicationResponse", oneof=0)
    _add(sframe, "body_chunk", 4, F.TYPE_MESSAGE, ".hatch.noise.BodyChunk", oneof=0)
    _add(sframe, "reset", 5, F.TYPE_MESSAGE, ".hatch.noise.Reset", oneof=0)

    sreq = env.message_type.add(name="ServiceRequest")
    _add(sreq, "service", 1, F.TYPE_ENUM, ".hatch.noise.ServiceType")
    _add(sreq, "payload", 2, F.TYPE_BYTES)

    sresp = env.message_type.add(name="ServiceResponse")
    _add(sresp, "payload", 1, F.TYPE_BYTES)
    pool.Add(env)

    _CACHE = {
        short: message_factory.GetMessageClass(pool.FindMessageTypeByName(full))
        for short, full in (
            ("NoiseTransportFrame", "ingress_rev_proxy.NoiseTransportFrame"),
            ("ApplicationRequest", "hatch.noise.ApplicationRequest"),
            ("ApplicationResponse", "hatch.noise.ApplicationResponse"),
            ("BodyChunk", "hatch.noise.BodyChunk"),
            ("Reset", "hatch.noise.Reset"),
            ("ServiceFrame", "hatch.noise.ServiceFrame"),
            ("ServiceRequest", "hatch.noise.ServiceRequest"),
            ("ServiceResponse", "hatch.noise.ServiceResponse"),
        )
    }
    return _CACHE
