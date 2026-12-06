const baseConfig = require('./playwright.config.js');

module.exports = {
  ...baseConfig,
  outputDir: baseConfig.outputDir.replace(/default$/, 'non-album-rescan'),
  projects: [
    {
      name: 'non-album-rescan',
      testMatch: /nonAlbumRarity\.spec\.js$/,
      grep: /FTC-NON-ALBUM-013 keeps a strongly inferred blank-Album track in its album only, flagged in Problematic Files and absent from Loose Tracks/,
      use: baseConfig.projects[0].use,
    },
  ],
};
