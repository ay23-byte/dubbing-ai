-- 0015 — Private dubbing delivery and worker-owned verification
-- Preserve workspace reads and trusted server privileges while denying browser mutations.
-- The partial unique index serializes active private jobs for the same project.
-- Verified artifacts are worker-owned. An editor must not rewrite evidence or replace
-- stored bytes after an independently verified delivery.
revoke insert, update, delete on public.exports from authenticated;
drop policy if exists exports_write_editor on public.exports;

drop policy if exists storage_objects_insert_editor on storage.objects;
create policy storage_objects_insert_editor on storage.objects
    for insert to authenticated
    with check (bucket_id = 'media' and app.can_write_object(name));
drop policy if exists storage_objects_update_editor on storage.objects;
create policy storage_objects_update_editor on storage.objects
    for update to authenticated
    using (bucket_id = 'media' and app.can_write_object(name))
    with check (bucket_id = 'media' and app.can_write_object(name));
drop policy if exists storage_objects_delete_editor on storage.objects;
create policy storage_objects_delete_editor on storage.objects
    for delete to authenticated
    using (bucket_id = 'media' and app.can_write_object(name));

-- Concurrent requests for different source uploads must not start two active dubs for one project.
create unique index if not exists dubbing_jobs_one_active_private_dub
    on public.dubbing_jobs(workspace_id,project_id)
    where idempotency_key like 'private-dub:%' and status in ('queued','running','paused');
