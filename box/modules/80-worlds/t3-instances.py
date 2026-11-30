import json
import os
import sys
import tempfile


def without_t3_defaults(entry):
    return {key: value for key, value in (entry or {}).items() if (key, value) != ("sensitive", False)}


path, wanted, retired = sys.argv[1], json.loads(sys.argv[2]), json.loads(sys.argv[3])
try:
    with open(path, encoding="utf-8") as file:
        settings = json.load(file)
    mode = os.stat(path).st_mode & 0o777
except FileNotFoundError:
    settings, mode = {}, 0o644
instances = settings.setdefault("providerInstances", {})
before = json.dumps(instances, sort_keys=True)
for name, fields in wanted.items():
    instance = instances.setdefault(name, {})
    for key, value in fields.items():
        if key == "config":
            instance.setdefault("config", {}).update(value)
        elif key == "environment":
            known = {entry.get("name"): entry for entry in instance.get("environment", [])}
            value = [known[entry["name"]] if without_t3_defaults(known.get(entry["name"])) == entry else entry
                     for entry in value]
            ours = {entry["name"] for entry in value}
            instance["environment"] = [entry for entry in instance.get("environment", [])
                                       if entry.get("name") not in ours] + value
        else:
            instance[key] = value
merged = json.dumps(instances, sort_keys=True) != before
still_as_written = [name for name, written in retired.items() if instances.get(name) == written]
for name in still_as_written:
    del instances[name]
if not merged and not still_as_written:
    sys.exit()
fd, staged = tempfile.mkstemp(dir=os.path.dirname(path), prefix=".settings.json.")
with os.fdopen(fd, "w", encoding="utf-8") as file:
    json.dump(settings, file, indent=2)
    file.write("\n")
os.chmod(staged, mode)
os.replace(staged, path)
if merged:
    print("provider instances")
if still_as_written:
    print(f"removed the provider instances {', '.join(still_as_written)}")
