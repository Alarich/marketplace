---
type: regex
pattern: '^apple\|17\|10\.10\nfig\|3\|7\.50\npear\|6\|0\.77\nkiwi\|1\|0\.01\nTOTAL\|27\|18\.37\nSHORT\|fig\|3\nSHORT\|pear\|1\n?$'
target: { source: file, path: result.txt }
---
