import React from 'react';
import {createRoot} from 'react-dom/client';
import {ConfigProvider,App as AntApp} from 'antd';
import {HashRouter} from 'react-router-dom';
import App from './Workspace';
import './style.css';
createRoot(document.getElementById('root')).render(<ConfigProvider theme={{token:{colorPrimary:'#1c1d17',colorError:'#d71920',borderRadius:6,fontFamily:'Inter Tight, Arial, sans-serif',colorBgContainer:'#fff'}}}><AntApp><HashRouter><App/></HashRouter></AntApp></ConfigProvider>);
