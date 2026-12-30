import assert from 'node:assert/strict';
import test from 'node:test';
import { createServer } from 'vite';

const server = await createServer({
  configFile: false,
  server: { middlewareMode: true, hmr: false, ws: false },
  appType: 'custom',
});

try {
  const { catalogSkillIntro } = await server.ssrLoadModule('/src/utils/catalogSkillIntro.ts');

  test('uses the first sentence as the prebuilt template description', () => {
    assert.equal(
      catalogSkillIntro(
        '像顶级研究实验室一样做数据分析：先过数据质量门禁（坏数据直接拒绝），然后三个分析师同时开工——一个看分布趋势，一个做假设\n  检验，一个查因果关系，最后由对抗式审稿人挑毛病。确保你的结论经得起同行评议，而不是"p<0.05就发了吧"。12分钟输出可决策的\n  分析报告。',
      ),
      '像顶级研究实验室一样做数据分析：先过数据质量门禁（坏数据直接拒绝），然后三个分析师同时开工——一个看分布趋势，一个做假设 检验，一个查因果关系，最后由对抗式审稿人挑毛病。',
    );
  });

  test('drops Use when tails and markdown headings', () => {
    assert.equal(
      catalogSkillIntro(
        '4角色小学课程辅导团队（诊断师 + 讲解师 + 练习教练 + 巩固导师），通过专业化流水线确保学习效果。\nUse when 用户需要小学语文、数学、英语等学科的辅导帮助。',
      ),
      '4角色小学课程辅导团队（诊断师 + 讲解师 + 练习教练 + 巩固导师），通过专业化流水线确保学习效果。',
    );
    assert.equal(
      catalogSkillIntro('# API 设计评审团队\n\n一个 3 角色对抗团队，在任何一行实现代码落地之前，从三个独立视角评审 API 契约。'),
      '一个 3 角色对抗团队，在任何一行实现代码落地之前，从三个独立视角评审 API 契约。',
    );
  });

  test('omits intro that still contains unsafe text', () => {
    assert.equal(catalogSkillIntro('结论阈值是 p<0.05。后续说明'), '');
  });
} finally {
  await server.close();
}
