from viewpoint_archive import local_service


def test_independent_ui_wrappers_and_equivalent_paths_share_one_resource(tmp_path, monkeypatch):
    created = []
    def factory(root, **options):
        resource = object()
        created.append((root, resource))
        return resource
    monkeypatch.setattr(local_service, "RunArchive", factory)
    local_service._archive_resource.clear()
    try:
        project = tmp_path / "project"
        root = project / "archive"
        root.mkdir(parents=True)
        def original_page():
            return local_service.get_local_archive(str(root), str(project))
        # A new UI function/source revision must not become a second DB owner.
        def updated_page():
            return local_service.get_local_archive(str(root / "."), str(project / "."))
        assert original_page() is updated_page()
        assert len(created) == 1
    finally:
        local_service._archive_resource.clear()
