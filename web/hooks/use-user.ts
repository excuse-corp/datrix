import { STORAGE_USERINFO_KEY } from '@/utils/constants/index';

const useUser = () => {
  try {
    return JSON.parse(window.localStorage.getItem(STORAGE_USERINFO_KEY) ?? 'null');
  } catch {
    return null;
  }
};

export default useUser;
