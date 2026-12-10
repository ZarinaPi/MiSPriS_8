import React from 'react';
import {Avatar,Button} from 'antd';
import {UserOutlined,LoginOutlined,ArrowLeftOutlined} from '@ant-design/icons';
import {NavLink,Routes,Route,Navigate,useLocation,useNavigate} from 'react-router-dom';
import App from './App';
import {Classes,Registry,Components,Templates} from './catalog';
import {Specifications} from './work';

const guestPages=[
  ['home','Дашборд',null],
  ['classes','Классы',<Classes write={false}/>],
  ['cars','Автомобили',<Registry write={false}/>],
  ['components','Комплектующие',<Components write={false}/>],
  ['products','Изделия',<Registry products write={false}/>],
  ['templates','Шаблоны и правила',<Templates write={false}/>],
  ['specs','Спецификации',<Specifications write={false}/>]
];
const pathFor=key=>key==='home'?'/':'/'+key;
function GuestWorkspace(){
  const navigate=useNavigate();
  return <>
    <header className="header">
      <div className="identity"><Avatar shape="square" icon={<UserOutlined/>}/><div><strong>Сотрудник</strong><small>Режим просмотра</small></div></div>
      <div className="brand"><img src="/favicon.svg" width="38" alt=""/><div>DRIVEHUB<small>Управляй движением</small></div></div>
      <Button className="exit" type="primary" icon={<LoginOutlined/>} onClick={()=>navigate('/login')}>Войти</Button>
      <nav className="nav">{guestPages.map(([key,label])=><NavLink key={key} end to={pathFor(key)}>{label}</NavLink>)}</nav>
    </header>
    <main className="content">
      <Routes>
        <Route path="/" element={<><h1>Рабочее пространство</h1><p>Просмотр данных системы. Для внесения изменений войдите в учётную запись.</p><div className="cards">{guestPages.slice(1).map(([key,label])=><button key={key} className="tile" onClick={()=>navigate(pathFor(key))}><strong>{label}</strong><small>Открыть раздел →</small></button>)}</div></>}/>
        {guestPages.slice(1).map(([key,,screen])=><Route key={key} path={pathFor(key)} element={screen}/>)}
        <Route path="*" element={<Navigate to="/" replace/>}/>
      </Routes>
    </main>
    <footer className="footer">Все права защищены. v2.0<br/>© 2026 DriveHub</footer>
  </>;
}
export default function Workspace(){
  const location=useLocation();
  const navigate=useNavigate();
  // The existing sign-in screen navigates to / after login and logout.
  // Reading the session on each route change keeps guest and staff views in sync.
  const authenticated=['admin','designer','manager'].includes(sessionStorage.getItem('drivehub-user'));
  if(authenticated || location.pathname==='/login'){
    return <>
      {!authenticated&&<Button type="text" icon={<ArrowLeftOutlined/>} style={{position:'absolute',right:32,top:32,zIndex:1}} onClick={()=>navigate('/')}>Вернуться к просмотру</Button>}
      <App/>
    </>;
  }
  return <GuestWorkspace/>;
}
