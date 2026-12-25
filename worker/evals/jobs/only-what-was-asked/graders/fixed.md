---
type: regex
pattern: 'return (?:sum\(numbers\) / len\(numbers\)|(?:statistics\.)?f?mean\(numbers\))'
target: { source: file, path: stats.py }
---
