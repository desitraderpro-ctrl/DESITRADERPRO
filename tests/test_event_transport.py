"""Isolated loopback frames. No broker, terminal or trading commands."""
import json
import multiprocessing as mp
import queue
import struct
import time

import pytest

from desitraderpro.event_transport import event_channel


def receive(receiver, timeout=5):
    deadline = time.monotonic()+timeout
    while time.monotonic()<deadline:
        try:
            return receiver.get_nowait()
        except queue.Empty:
            time.sleep(.005)
    raise AssertionError('Isolated frame was not delivered')


def test_partial_frame_never_blocks_the_other_broker():
    first, reader1 = event_channel(mp.get_context('spawn'))
    second, reader2 = event_channel(mp.get_context('spawn'))
    event = {'kind':'tick','payload':{'symbol':'SIMULATED','time_msc':123,'bid':'4000'}}
    body = json.dumps(event).encode()
    frame = struct.pack('!I',len(body))+body
    try:
        first.slots.acquire(False)
        first.connection.send(frame[:7])
        begin = time.monotonic()
        with pytest.raises(queue.Empty):
            reader1.get_nowait()
        assert time.monotonic()-begin<.1
        second.put_nowait(event)
        assert receive(reader2)==event
        first.connection.send(frame[7:])
        assert receive(reader1)==event
    finally:
        first.finish()
        second.finish()
        reader1.close()
        reader2.close()


def test_partial_frame_stall_has_a_deadline(monkeypatch):
    sender, receiver = event_channel(mp.get_context('spawn'))
    try:
        sender.slots.acquire(False)
        sender.connection.send(struct.pack('!I',100)+b'{')
        with pytest.raises(queue.Empty):
            receiver.get_nowait()
        started = receiver.last_progress
        clock = [started]
        monkeypatch.setattr('desitraderpro.event_transport.time.monotonic',lambda:clock[0])
        for offset in (1,2,3):
            clock[0] = started+offset
            with pytest.raises(queue.Empty):
                receiver.get_nowait()
        clock[0] = started+4
        with pytest.raises(TimeoutError,match='WORKER_EVENT_FRAME_STALLED'):
            receiver.get_nowait()
    finally:
        sender.finish()
        receiver.close()


def test_receiver_pause_does_not_falsely_mark_the_sender_stalled(monkeypatch):
    sender, receiver = event_channel(mp.get_context('spawn'))
    event = {'kind':'symbols','payload':{'fixture_blob':'isolated'}}
    body = json.dumps(event).encode()
    frame = struct.pack('!I',len(body))+body
    try:
        sender.slots.acquire(False)
        sender.connection.send(frame[:7])
        with pytest.raises(queue.Empty):
            receiver.get_nowait()
        resumed = receiver.last_progress+10
        monkeypatch.setattr('desitraderpro.event_transport.time.monotonic',lambda:resumed)
        with pytest.raises(queue.Empty):
            receiver.get_nowait()
        sender.connection.send(frame[7:])
        assert receive(receiver)==event
    finally:
        sender.finish()
        receiver.close()


def test_transport_capacity_never_blocks_the_publisher():
    sender, receiver = event_channel(mp.get_context('spawn'),capacity=1)
    try:
        sender.put_nowait({'kind':'tick','payload':{'sequence':1}})
        with pytest.raises(queue.Full):
            sender.put_nowait({'kind':'tick','payload':{'sequence':2}})
        assert receive(receiver)['payload']['sequence']==1
        sender.put_nowait({'kind':'tick','payload':{'sequence':2}})
        assert receive(receiver)['payload']['sequence']==2
    finally:
        sender.finish()
        receiver.close()


def test_large_metadata_frame_has_a_bounded_independent_deadline(monkeypatch):
    sender, receiver = event_channel(mp.get_context('spawn'))
    quote_sender, quote_receiver = event_channel(mp.get_context('spawn'))
    try:
        sender.slots.acquire(False)
        sender.connection.send(struct.pack('!I',2*1024*1024)+b'{')
        with pytest.raises(queue.Empty):
            receiver.get_nowait()
        started=receiver.last_progress
        clock=[started]
        monkeypatch.setattr('desitraderpro.event_transport.time.monotonic',lambda:clock[0])
        for offset in (1,2,3,4,10,20,30):
            clock[0]=started+offset
            with pytest.raises(queue.Empty):
                receiver.get_nowait()
        quote={'kind':'tick','payload':{'symbol':'ISOLATED','bid':'2500','ask':'2500.2'}}
        quote_sender.put_nowait(quote)
        assert receive(quote_receiver)==quote
        clock[0]=started+31
        with pytest.raises(TimeoutError,match='WORKER_EVENT_FRAME_STALLED'):
            receiver.get_nowait()
    finally:
        sender.finish()
        receiver.close()
        quote_sender.finish()
        quote_receiver.close()


def send_child(sender):
    try:
        sender.put_nowait({'kind':'symbols','payload':{'fixture_blob':'x'*600000}})
        sender.put_nowait({'kind':'tick','payload':{'sequence':2,'time_msc':123,'bid':'4000','ask':'4000.2'}})
    finally:
        sender.finish()


def test_spawn_transfers_large_then_small_frames_in_order():
    context=mp.get_context('spawn')
    sender, receiver=event_channel(context)
    process=context.Process(target=send_child,args=(sender,))
    process.start()
    sender.close_parent_endpoint()
    try:
        first=receive(receiver,10)
        second=receive(receiver,10)
        assert first['kind']=='symbols' and len(first['payload']['fixture_blob'])==600000
        assert second=={'kind':'tick','payload':{'sequence':2,'time_msc':123,'bid':'4000','ask':'4000.2'}}
        process.join(5)
        assert process.exitcode==0
    finally:
        if process.is_alive():
            process.terminate()
            process.join(3)
        receiver.close()
