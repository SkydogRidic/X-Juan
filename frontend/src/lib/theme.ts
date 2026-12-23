import { useEffect } from 'react';

export type Theme = 'visitor' | 'admin';

/** 切换全局主题（body[data-theme]），页面卸载时恢复 visitor。 */
export function useTheme(theme: Theme) {
  useEffect(() => {
    document.body.dataset.theme = theme;
    return () => {
      document.body.dataset.theme = 'visitor';
    };
  }, [theme]);
}
