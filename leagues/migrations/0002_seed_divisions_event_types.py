"""Data migration: seed the three Divisions and the four event types."""

from django.db import migrations

DIVISIONS = [
    # name, slug, skill_level, order
    ("Beginner", "beginner", "BEGINNER", 1),
    ("Intermediate", "intermediate", "INTERMEDIATE", 2),
    ("Advanced", "advanced", "ADVANCED", 3),
]

EVENT_TYPES = [
    # name, slug, team_size, gender_rule, is_individual, order
    ("Mixed Doubles", "mixed-doubles", 2, "MIXED", False, 1),
    ("Men's Doubles", "mens-doubles", 2, "MEN", False, 2),
    ("Women's Doubles", "womens-doubles", 2, "WOMEN", False, 3),
    ("Scramble", "scramble", 1, "ANY", True, 4),
]


def seed(apps, schema_editor):
    Division = apps.get_model("leagues", "Division")
    EventType = apps.get_model("leagues", "EventType")
    for name, slug, skill, order in DIVISIONS:
        Division.objects.update_or_create(slug=slug, defaults={"name": name, "skill_level": skill, "order": order})
    for name, slug, size, rule, individual, order in EVENT_TYPES:
        EventType.objects.update_or_create(
            slug=slug,
            defaults={
                "name": name,
                "team_size": size,
                "gender_rule": rule,
                "is_individual": individual,
                "order": order,
            },
        )


def unseed(apps, schema_editor):
    apps.get_model("leagues", "Division").objects.filter(slug__in=[d[1] for d in DIVISIONS]).delete()
    apps.get_model("leagues", "EventType").objects.filter(slug__in=[e[1] for e in EVENT_TYPES]).delete()


class Migration(migrations.Migration):
    dependencies = [("leagues", "0001_initial")]

    operations = [migrations.RunPython(seed, unseed)]
