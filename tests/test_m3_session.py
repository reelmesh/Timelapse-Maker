"""Opt-in bounded GUI/MCP lifecycle endurance, not a playback cadence benchmark."""
from collections import deque
import json
import os
from pathlib import Path
import statistics
import subprocess
import sys
import time

import pytest

pytest.importorskip('mcp.server.lowlevel')
import anyio
from mcp import Client, StdioServerParameters
from benchmarks.engine.gui_catalog_benchmark import process_memory
from timelapse_maker.app import Gdk, Gio, GLib, _ScanRequest
from timelapse_maker.engine import find_sequences
from timelapse_maker.project import load_project
from test_m3_viewer import snapshot, until
from test_relink_ui import require_drawn, settle, window_for_test
from test_workspace import wait_io, wait_preview

pytestmark = pytest.mark.skipif(
    not os.environ.get('PTM_M3_SESSION_SECONDS') or not os.environ.get('PTM_REAL_PHOTOS')
    or not os.environ.get('PTM_TEST_RENDERER') or Gdk.Display.get_default() is None,
    reason='requires explicit duration and guarded real-photo native/Wayland runtime')


def test_long_lived_gui_mcp_workspace_cycles(tmp_path, monkeypatch):
    duration = int(os.environ['PTM_M3_SESSION_SECONDS'])
    assert 20 <= duration <= 1800
    original = next(s for s in find_sequences(Path(os.environ['PTM_REAL_PHOTOS'])) if s.frame_count == 115)
    def inventory():
        return [(p.stat().st_size, p.stat().st_mtime_ns, p.stat().st_ctime_ns) for p in original.frames]
    before = inventory()
    source = tmp_path / 'photos'; source.mkdir()
    for p in original.frames: (source / p.name).symlink_to(p)
    repo = Path(__file__).resolve().parents[1]
    environment = dict(os.environ)
    environment.pop('DISPLAY', None); environment.pop('WAYLAND_DISPLAY', None)
    if os.environ.get('PTM_INSTALLED_CHECK'):
        import timelapse_maker
        assert Path(timelapse_maker.__file__).is_relative_to('/app/')
        command = ['/app/bin/timelapse-maker']
        cwd = tmp_path
        environment.pop('PYTHONPATH', None)
    else:
        command = [sys.executable, '-m', 'timelapse_maker']
        cwd = repo
        environment['PYTHONPATH'] = os.pathsep.join(filter(None, (str(repo), environment.get('PYTHONPATH'))))
    def cli(*args):
        result = subprocess.run([*command, *map(str,args), '--json'], cwd=cwd,
                                env=environment, capture_output=True, text=True, timeout=30)
        assert result.returncode == 0, result.stderr + result.stdout
        return json.loads(result.stdout)
    window = window_for_test(full=True)
    cache_root = tmp_path / 'gui-cache'
    monkeypatch.setattr(window, '_preview_cache_root', lambda: cache_root)
    gui_path, mcp_path = tmp_path / 'gui.tlmaker', tmp_path / 'mcp.tlmaker'
    report = {'requested_seconds':duration, 'source_frames':115, 'checkpoints':[], 'errors':[],
              'heartbeat_count':0, 'heartbeat_max_ms':0, 'playback_presentations':0, 'gtk_ticks':0, 'playback_snapshots':0}
    beats = deque(maxlen=2048)
    last = time.monotonic()
    def heartbeat():
        nonlocal last
        now = time.monotonic(); gap = (now-last)*1000; last=now
        beats.append(gap); report['heartbeat_count'] += 1
        report['heartbeat_max_ms'] = max(report['heartbeat_max_ms'],gap)
        return True
    timer = None
    presented_indices = set()
    original_tick = window._play_preview_tick
    def tick(*args):
        report['gtk_ticks']+=1
        return original_tick(*args)
    monkeypatch.setattr(window,'_play_preview_tick',tick)
    original_snapshot=window.preview_area._snapshot_func
    def painted(*args):
        result=original_snapshot(*args)
        if window._playing:report['playback_snapshots']+=1
        return result
    window.preview_area._snapshot_func=painted
    def counted(original_present):
        def present(*args):
            result = original_present(*args)
            if window._playing and window.preview_pixbuf is not None:
                report['playback_presentations'] += 1
                presented_indices.add(window._preview_index)
                if window._preview_path != window._preview_frames[window._source_preview_index(window._preview_index)]:
                    report['errors'].append('Playback path/index mismatch')
            return result
        return present
    monkeypatch.setattr(window, '_present_playback_frame', counted(window._present_playback_frame))
    # Play reads proxy media through the light scrub path; count those frames the same way.
    monkeypatch.setattr(window, '_scrub_preview', counted(window._scrub_preview))
    def pump(seconds):
        end=time.monotonic()+seconds
        while time.monotonic()<end:
            while GLib.MainContext.default().pending(): GLib.MainContext.default().iteration(False)
            time.sleep(.003)
    def resources():
        values={line.split(':')[0]:line.split(':')[1].strip() for line in Path('/proc/self/status').read_text().splitlines()}
        _rss,total,swap,children=process_memory(os.getpid())
        assert swap==0
        return {'aggregate_rss_mib':total/1024,'descendants':children,'rss_mib':int(values['VmRSS'].split()[0])/1024,'threads':int(values['Threads']),
                'fds':len(list(Path('/proc/self/fd').iterdir()))}
    started=time.monotonic()
    try:
        window._drop_folder(None, Gio.File.new_for_path(str(source)), 0,0);wait_preview(window)
        # An import must be confirmed in Review before Edit opens; otherwise Framing bounces back to Import.
        window._confirm_import();settle();wait_preview(window)
        window.tabs['Framing'].set_active(True);settle()
        window._set_crop((100,200,640,480));window._commit_project_from_ui()
        window._write_project(gui_path);wait_io(window)
        baseline=window.history.current
        mcp_path.write_bytes(gui_path.read_bytes())
        clip_id=baseline.clips[0].id
        cli_initial=cli('frame-inspect',gui_path,'--clip',clip_id,'--source-index',0)
        last=time.monotonic();timer=GLib.timeout_add(16,heartbeat)
        server=StdioServerParameters(command=command[0],
            args=[*command[1:],'mcp','--write-root',str(tmp_path),'--read-root',str(original.directory),
                  '--cache-dir',str(tmp_path/'mcp-cache')],cwd=str(cwd),env=environment)
        async def exercise():
            with anyio.fail_after(duration+120):
                async with Client(server,mode='auto',read_timeout_seconds=30) as client:
                    async def call(name,**args):
                        result=await client.call_tool(name,args)
                        assert not result.is_error,result.structured_content
                        return result.structured_content
                    opened=await call('project_open',path=str(mcp_path))
                    args={'session_id':opened['session_id'],'expected_revision':opened['revision']}
                    cycle=0; session_start=time.monotonic()
                    while time.monotonic()-session_start<duration or cycle<3:
                        cycle+=1
                        # Two independent files share semantic snapshots, never stale writer overrides.
                        x=100+cycle%3
                        old=window.history.current
                        window._set_crop((x,200,640,480));window._commit_project_from_ui()
                        edited=window.history.current
                        window._undo_project();wait_preview(window);assert window.history.current==old
                        window._redo_project();wait_preview(window);assert window.history.current==edited
                        for name,extra in [('project_edit',{'patch':{'clip':clip_id,'crop':{'crop_enabled':True,'crop_x':x,'crop_y':200,'crop_width':640,'crop_height':480}}}),
                                           ('project_history',{'action':'undo'}),('project_history',{'action':'redo'})]:
                            state=await call(name,**args,**extra);args['expected_revision']=state['revision']
                        window.present();pump(.25);require_drawn(window)
                        window.play_button.set_active(True)
                        until(lambda:window._proxy_play and not window._proxy_waiting,seconds=60)  # plays from proxy media
                        count=report['playback_presentations'];ticks=report['gtk_ticks'];painted_count=report['playback_snapshots']
                        presented_indices.clear();pump(5)
                        state={'cycle':cycle,'playing':window._playing,'mapped':window.get_mapped(),'active':window.is_active(),
                               'tick_id':window._play_source,'ready':window._play_ready is not None,
                               'worker_active':window._still_runner is not None,'label':window.preview_label.get_text(),
                               'presentations':report['playback_presentations']-count,'gtk_ticks':report['gtk_ticks']-ticks,
                               'snapshot_submissions':report['playback_snapshots']-painted_count}
                        report['last_playback_state']=state
                        if not (report['playback_presentations']>count+10 and len(presented_indices)>10):
                            require_drawn(window)  # stalled playback in a hidden window is the environment
                            snapshot(window,tmp_path/'session-playback-failure.png')
                            pytest.fail(str(state))
                        window.play_button.set_active(False);wait_preview(window)
                        window._preview_index=(cycle*17)%115;window._update_preview();wait_preview(window)
                        # Imports auto-detect a lens profile, so later stages show a corrected (tile-less) source;
                        # 1:1 source tiles are inspected on the Lens stage, whose Source view is uncorrected.
                        window.framing_tool.set_active_id('lens');settle();wait_preview(window)
                        window._viewer_zoom(window.preview_area,'actual')
                        until(lambda:bool(window._detail_tiles) and window._detail_runner is None,seconds=30)
                        assert len(window._detail_tiles)<=4 and not window._detail_error
                        window._viewer_pan_begin(window.preview_area);window._viewer_pan(window.preview_area,30,-20)
                        window._queue_detail();until(lambda:bool(window._detail_tiles) and window._detail_runner is None,seconds=30)
                        window._viewer_zoom(window.preview_area,'fit')
                        window.framing_tool.set_active_id('crop');settle();wait_preview(window)
                        assert not window._detail_tiles and window.history.current==edited
                        window._write_project(gui_path);wait_io(window)
                        await call('project_save',**args)
                        assert load_project(gui_path)==load_project(mcp_path)==edited
                        metadata=await call('frame_inspect',**args,clip_id=clip_id,source_index=0)
                        assert {k:v for k,v in metadata.items() if k!='revision'}==cli_initial
                        assert window._playback_cache is None  # Play read proxies
                        window._reset_project()
                        until(lambda:not window._playback_closing and window._still_runner is None and window._detail_runner is None)
                        assert not window._thumbnail_cache and not window._detail_tiles
                        assert not list(cache_root.rglob('session-*')) and not list(cache_root.rglob('detail-*'))
                        window._request_scan(_ScanRequest('open',path=gui_path));wait_preview(window)
                        window.tabs['Framing'].set_active(True);pump(.05)
                        assert window.history.current==window.saved_project==edited
                        assert not window._playing and all(v.scale==0 for v in window._viewports.values())
                        until(lambda:window._still_runner is None and window._detail_runner is None and window._thumbnail_active is None and not window._thumbnail_pending,seconds=30)
                        assert len(window.history._undo)<=100 and len(window._thumbnail_cache)<=128
                        report['checkpoints'].append({'cycle':cycle,'seconds':time.monotonic()-session_start,
                                                       'revision':args['expected_revision'],'playback_state':state,'distinct_playback_indices':len(presented_indices),**resources()})
                        (tmp_path/'session-progress.json').write_text(json.dumps(report['checkpoints'][-1]))
                        assert not report['errors'],report['errors']
                    report['session_seconds']=time.monotonic()-session_start
                    report['cycles']=cycle
                    stale=await client.call_tool('project_save',{**args,'expected_revision':opened['revision']})
                    assert stale.is_error
                    await call('project_close',session_id=opened['session_id'])
                    reopened=await call('project_open',path=str(mcp_path))
                    assert reopened['clips'][0]['id']==clip_id and reopened['clips'][0]['available']
                    await call('project_close',session_id=reopened['session_id'])
        async def run_session():
            async with anyio.create_task_group() as tasks:
                async def pump_events():
                    while True:
                        while GLib.MainContext.default().pending(): GLib.MainContext.default().iteration(False)
                        await anyio.sleep(.005)
                tasks.start_soon(pump_events)
                await exercise()
                tasks.cancel_scope.cancel()
        anyio.run(run_session)
        # Stop the heartbeat while performing synchronous diagnostic/CLI work.
        GLib.source_remove(timer);timer=None
        snapshot(window,tmp_path/'session-final.png')
        assert cli('frame-inspect',mcp_path,'--clip',clip_id,'--source-index',0)==cli_initial
        assert load_project(gui_path)==load_project(mcp_path)
        rows=report['checkpoints']
        if duration>=600:assert len(rows)>=8,rows
        # Compare settled windows after warmup; this is a finite regression bound, not leak proof.
        if len(rows)>=8:
            warm=rows[2:5];late=rows[-3:]
            report['settled_rss_growth_mib']=statistics.median(r['rss_mib'] for r in late)-statistics.median(r['rss_mib'] for r in warm)
            assert report['settled_rss_growth_mib']<64,rows
            report['settled_aggregate_rss_growth_mib']=statistics.median(r['aggregate_rss_mib'] for r in late)-statistics.median(r['aggregate_rss_mib'] for r in warm)
            assert report['settled_aggregate_rss_growth_mib']<96,rows
            assert max(r['descendants'] for r in late)<=max(r['descendants'] for r in warm),rows
            # Floors, not peaks: a checkpoint that lands while a renderer runs holds ~14 more pipes; a leak lifts the floor.
            assert min(r['fds'] for r in late)<=min(r['fds'] for r in warm)+4,rows
            assert max(r['threads'] for r in late)<=max(r['threads'] for r in warm)+2,rows
        assert report['heartbeat_max_ms']<500,report['heartbeat_max_ms']
    finally:
        if timer is not None:GLib.source_remove(timer)
        window._stop_background_work();window.destroy();settle()
        report.update(total_seconds=time.monotonic()-started,heartbeat_tail_count=len(beats),
                      heartbeat_tail_p99_ms=sorted(beats)[int((len(beats)-1)*.99)] if beats else None,
                      originals_unchanged=inventory()==before)
        (tmp_path/'session-report.json').write_text(json.dumps(report,indent=2)+'\n')
    assert report['originals_unchanged'] and not report['errors']
    assert not list((tmp_path/'mcp-cache').iterdir())
    assert not list(cache_root.rglob('session-*')) and not list(cache_root.rglob('detail-*'))
