// The installed app runs the dashboard from this repo (skills, CLAUDE.md and state live here).
// Bake the repo path into the build; change it later by editing root.txt in the app's resources folder.
const fs = require('fs'), path = require('path')
const root = path.resolve(__dirname, '..')
fs.writeFileSync(path.join(__dirname, 'root.txt'), root + '\n')
console.log('root.txt ->', root)
