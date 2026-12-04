"""Data migration: Scramble was removed from the app, so delete its seeded event type.

It's only deleted if no competition uses it (competitions protect their event type).
"""

from django.db import migrations


def delete_scramble(apps, schema_editor):
    EventType = apps.get_model("leagues", "EventType")
    EventType.objects.filter(slug="scramble", competitions__isnull=True).delete()


def restore_scramble(apps, schema_editor):
    EventType = apps.get_model("leagues", "EventType")
    EventType.objects.get_or_create(
        slug="scramble", defaults={"name": "Scramble", "team_size": 2, "gender_rule": "MIXED", "order": 4}
    )


class Migration(migrations.Migration):
    dependencies = [("leagues", "0003_remove_scramble_and_auto_confirm")]

    operations = [migrations.RunPython(delete_scramble, restore_scramble)]
