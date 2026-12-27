import { entryRoute, navigation, routes, routeUrl, workspaceLinks, workspacePath } from '../../config/navigation';
import { endDemoSession, getDemoRole } from '../../services/demo-session';
import { errorMessage, loadMemberProfile, loadPoints, logoutMember, memberState } from '../../services/member-session';
import { RequestError } from '../../services/request';
import { employeeSignedIn, loadStaffProfile, logoutEmployee } from '../../services/staff-session';
import type { StaffProfile } from '../../services/staff-session';

Component({
  options: { styleIsolation: 'apply-shared' },
  data: {
    tabIcons: { 首页: '⌂', 积分: '▤', 商城: '◇', 订单: '▧', 我的: '○', 工作台: '⌂', 客户: '◎', 回访: '▤' },
    serviceIcons: {
      '/pages/points/index': 'star', '/pages/member/clinic': 'location',
      '/pages/orders/index': 'file', '/pages/member/profile': 'user',
      '/pages/staff/customers': 'usergroup', '/pages/staff/tasks': 'time',
      '/pages/staff/qrcode': 'qrcode', '/pages/staff/verify': 'scan', '/pages/staff/profile': 'user',
    },
    permitted: false,
    realMember: false,
    memberVersion: 0,
    memberName: '',
    memberNumber: '',
    memberError: '',
    realEmployee: false,
    staffProfile: null as StaffProfile | null,
    staffError: '',
    points: '',
    logoutPending: false,
    path: '',
    title: '',
    roleLabel: '',
    emptyText: '',
    backUrl: '',
    links: [] as ReturnType<typeof workspaceLinks>,
    tabs: [] as ReadonlyArray<{ path: string; label: string }>,
  },
  lifetimes: {
    detached() { this.data.memberVersion++; },
  },
  pageLifetimes: {
    show() {
      this.data.memberVersion++;
      const pages = getCurrentPages();
      const page = pages[pages.length - 1];
      const path = `/${page.route}`;
      const route = routes[path];
      const realMember = memberState() === 'member' && route?.role === 'member';
      const realEmployee = employeeSignedIn() && route?.role === 'employee';
      if (!route || (!realMember && !realEmployee && getDemoRole() !== route.role)) {
        this.setData({ permitted: false });
        return;
      }
      const id = page.options?.id;
      const missingId = Boolean(route.id && routeUrl(path, id) === path);
      const parent = route.back && missingId && routes[route.back].id
        ? (routes[route.back].back ?? workspacePath(route.role))
        : route.back;
      this.setData({
        permitted: true,
        realMember,
        memberName: '',
        memberNumber: '',
        memberError: '',
        realEmployee,
        staffProfile: null,
        staffError: '',
        path,
        title: route.title,
        roleLabel: navigation[route.role].label,
        emptyText: realMember && path === '/pages/points/index' ? '正在读取积分…'
          : missingId ? '缺少有效标识，请返回列表。'
          : realEmployee && path === '/pages/staff/profile' ? '' : (route.empty ?? ''),
        points: '',
        backUrl: parent ? routeUrl(parent, routes[parent].id ? id : undefined) : '',
        links: missingId ? [] : workspaceLinks(path, id),
        tabs: route.back ? [] : navigation[route.role].tabs,
      });
      if (realMember && ['/pages/member/home', '/pages/member/profile'].includes(path)) this.fetchMember();
      if (realMember && path === '/pages/points/index') this.fetchPoints();
      if (realEmployee && ['/pages/staff/dashboard', '/pages/staff/profile'].includes(path)) this.fetchStaffProfile();
    },
    hide() {
      this.data.memberVersion++;
      this.setData({ permitted: false, staffProfile: null, memberName: '', memberNumber: '', points: '', memberError: '' });
    },
  },
  methods: {
    async fetchMember() {
      const version = ++this.data.memberVersion;
      this.setData({ memberError: '', memberName: '', memberNumber: '', points: '' });
      try {
        const profile = await loadMemberProfile();
        if (version !== this.data.memberVersion) return;
        const points = this.data.path === '/pages/member/home' ? await loadPoints() : '';
        if (version === this.data.memberVersion && memberState() === 'member') {
          this.setData({ memberName: profile.name, memberNumber: profile.member_no, points });
        }
      } catch (error) {
        if (version !== this.data.memberVersion) return;
        if (error instanceof RequestError && error.status === 401 && memberState() !== 'member') {
          wx.reLaunch({ url: entryRoute });
        } else {
          this.setData({ memberError: errorMessage(error) });
        }
      }
    },
    async fetchStaffProfile() {
      this.setData({ staffError: '' });
      try {
        const staffProfile = await loadStaffProfile();
        if (this.data.permitted && this.data.realEmployee) this.setData({ staffProfile });
      } catch (error) {
        if (!this.data.permitted || !this.data.realEmployee) return;
        if (error instanceof RequestError && error.status === 401 && !employeeSignedIn()) {
          wx.reLaunch({ url: entryRoute + '?employeeExpired=1' });
        } else {
          this.setData({ staffError: errorMessage(error) });
        }
      }
    },
    async fetchPoints() {
      try {
        const points = await loadPoints();
        if (this.data.permitted) this.setData({ points, emptyText: '' });
      } catch (error) {
        if (this.data.permitted) this.setData({ emptyText: errorMessage(error) });
      }
    },
    returnToParent() {
      const fallback = this.data.backUrl;
      if (!fallback) return;
      if (getCurrentPages().length > 1) {
        wx.navigateBack({ fail: () => wx.redirectTo({ url: fallback }) });
      } else {
        wx.redirectTo({ url: fallback });
      }
    },
    async returnToEntry() {
      if (this.data.logoutPending) return;
      if (this.data.realMember || this.data.realEmployee) {
        this.setData({ logoutPending: true });
        try {
          if (this.data.realEmployee) await logoutEmployee();
          else await logoutMember();
        } catch (error) {
          wx.showToast({ title: errorMessage(error), icon: 'none' });
          return;
        } finally {
          this.setData({ logoutPending: false });
        }
      }
      endDemoSession();
      wx.reLaunch({
        url: entryRoute,
        fail: () => wx.showToast({ title: '页面打开失败，请重试', icon: 'none' }),
      });
    },
  },
});
